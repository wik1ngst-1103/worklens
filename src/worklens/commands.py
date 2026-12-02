"""Command implementations behind the CLI; ``cli.py`` stays a thin Typer layer.

Functions here raise :class:`CliError` (with the exit code) for anything the user should
see as an error. ``telegram_client``, ``installer`` and ``get_provider`` are module-level
hooks so tests can replace them; callers always look them up through this module.
"""

from __future__ import annotations

import fnmatch
import json
import sqlite3
import sys
import tomllib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any, get_args
from zoneinfo import ZoneInfo

import tomli_w
from pydantic import BaseModel, ValidationError
from rich.console import Console
from rich.progress import BarColumn, MofNCompleteColumn, Progress, TextColumn

from worklens.config import (
    Config,
    ScheduleConfig,
    _prune,
    config_path,
    consent_valid,
    data_dir,
    default_output_dir,
    load_config,
    save_config,
)
from worklens.ingest.incremental import IngestStats, ingest_incremental
from worklens.llm import (
    CONFIRM_PHRASE,
    EXTERNAL_WARNING_EN,
    EXTERNAL_WARNING_VI,
    ConsentRequired,
    LLMError,
    LLMProvider,
    confirmation_matches,
    consent_target,
    get_provider,
    record_consent,
)
from worklens.notify.telegram import NotifyError, TelegramClient
from worklens.periods import (
    PERIOD_ARGS,
    Lang,
    Period,
    custom_period,
    last_complete_period,
    parse_period_arg,
    periods_between,
    resolve_tz,
)
from worklens.projects import ProjectRef
from worklens.report import ReportData, build_report, render_pdf, report_filename
from worklens.report.i18n import fmt_hours
from worklens.schedule.installers import InstallerError, detect_installer, get_installer
from worklens.schedule.runner import (
    RunItem,
    RunSummary,
    due_at,
    report_caption,
    run_due,
    run_schedule_period,
)
from worklens.secrets import SecretName, get_secret, secret_source, set_secret
from worklens.store import connect, repo
from worklens.store.search import search
from worklens.timeline import clip, merge_segments, total_minutes

ITEM_TYPES: tuple[str, ...] = get_args(repo.ItemType)

stderr = Console(stderr=True)


class CliError(Exception):
    """A user-facing error; ``code`` is the process exit code (1 user error, 2 runtime)."""

    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(message)
        self.code = code


# --- hooks (replaced in tests) -------------------------------------------------------------


def telegram_client(cfg: Config, token: str | None = None) -> Any:
    """A Telegram client for ``token`` (default: the stored token), or None if no token."""
    tok = token or get_secret("telegram_token", cfg)
    if not tok:
        return None
    return TelegramClient(
        tok, redact_opts=(tuple(cfg.redact.extra_patterns), cfg.redact.redact_emails)
    )


def installer() -> tuple[str, ModuleType]:
    """(name, module) of the OS scheduler backend for this machine."""
    name = detect_installer()
    return name, get_installer(name)


def _provider(cfg: Config) -> LLMProvider:
    return get_provider(cfg)


def _telegram(cfg: Config) -> Any:
    return telegram_client(cfg)


# --- config / store / periods --------------------------------------------------------------


def load() -> Config:
    path = config_path()
    try:
        return load_config(path)
    except (OSError, tomllib.TOMLDecodeError, ValidationError) as e:
        raise CliError(f"Invalid config file {path}:\n{e}") from None


def open_store() -> sqlite3.Connection:
    return connect(data_dir() / "worklens.db")


def tz_of(cfg: Config) -> ZoneInfo:
    try:
        return resolve_tz(cfg.time.timezone)
    except ValueError as e:
        raise CliError(f"{e} (fix: worklens config set time.timezone <IANA name>)") from None


def stdin_is_tty() -> bool:
    try:
        return sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


def is_tty() -> bool:
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


@contextmanager
def progress_bar(label: str, enabled: bool) -> Iterator[Callable[[int, int], None] | None]:
    """A transient progress bar on stderr (yields None when disabled)."""
    if not enabled:
        yield None
        return
    with Progress(
        TextColumn("{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        console=stderr,
        transient=True,
    ) as p:
        task = p.add_task(label, total=None)

        def cb(done: int, total: int) -> None:
            p.update(task, completed=done, total=total)

        yield cb


def refresh(conn: sqlite3.Connection, cfg: Config, *, progress: bool | None = None) -> IngestStats:
    """Ingest new transcript lines (progress bar only on a terminal)."""
    show = stderr.is_terminal if progress is None else progress
    with progress_bar("Indexing transcripts", show) as cb:
        return ingest_incremental(conn, cfg, progress=cb)


def parse_date(value: str, option: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise CliError(f"{option}: expected a date as YYYY-MM-DD, got {value!r}") from None


def midnight(d: date, tz: ZoneInfo) -> datetime:
    return datetime.combine(d, time(), tzinfo=tz)


def now_in(tz: ZoneInfo) -> datetime:
    return datetime.now(tz)


def resolve_period(
    cfg: Config,
    period: str | None,
    from_: str | None,
    to: str | None,
    *,
    default: str | None = "last-week",
) -> Period | None:
    tz = tz_of(cfg)
    if period and (from_ or to):
        raise CliError("Use either --period or --from/--to, not both.")
    if from_ or to:
        if not (from_ and to):
            raise CliError("--from and --to must be given together.")
        try:
            return custom_period(parse_date(from_, "--from"), parse_date(to, "--to"), tz)
        except ValueError as e:
            raise CliError(str(e)) from None
    name = period or default
    if name is None:
        return None
    try:
        return parse_period_arg(name, now_in(tz), tz)
    except ValueError as e:
        raise CliError(str(e)) from None


def period_json(p: Period, lang: Lang) -> dict[str, str]:
    return {
        "from": p.start.date().isoformat(),
        "to": (p.end - timedelta(days=1)).date().isoformat(),
        "label": p.label(lang),
        "kind": p.kind,
    }


def _denied(ref: ProjectRef, cfg: Config) -> bool:
    return any(
        fnmatch.fnmatch(ref.name, p) or fnmatch.fnmatch(ref.id, p)
        for p in cfg.projects.deny_projects
    )


def select_projects(
    conn: sqlite3.Connection, wanted: list[str]
) -> tuple[list[str] | None, list[str] | None]:
    """Project ids and names matching ``wanted`` (names, ids or globs); None = all."""
    if not wanted:
        return None, None
    refs = repo.list_projects(conn)

    def hit(ref: ProjectRef, w: str) -> bool:
        return w in (ref.name, ref.id) or fnmatch.fnmatchcase(ref.name, w)

    unknown = [w for w in wanted if not any(hit(r, w) for r in refs)]
    if unknown:
        raise CliError(
            f"Unknown project(s): {', '.join(unknown)}. See `worklens projects` for names."
        )
    chosen = [r for r in refs if any(hit(r, w) for w in wanted)]
    return [r.id for r in chosen], [r.name for r in chosen]


# --- projects ------------------------------------------------------------------------------


@dataclass(frozen=True)
class ProjectStat:
    name: str
    id: str
    sessions: int
    hours: float
    last_active: datetime


def project_stats(
    conn: sqlite3.Connection, cfg: Config, period: Period, ids: list[str] | None = None
) -> list[ProjectStat]:
    """Active projects in ``period`` (deny-listed excluded), most hours first."""
    out: list[ProjectStat] = []
    for ref in repo.list_projects(conn):
        if (ids is not None and ref.id not in ids) or _denied(ref, cfg):
            continue
        by_session = {
            sid: merge_segments(clip(segs, period))
            for sid, segs in repo.segments_by_session_in(
                conn, period.start, period.end, ref.id
            ).items()
        }
        segs = [s for ss in by_session.values() for s in ss]
        if not segs:
            continue
        out.append(
            ProjectStat(
                name=ref.name,
                id=ref.id,
                sessions=sum(1 for ss in by_session.values() if ss),
                hours=total_minutes(merge_segments(segs)) / 60.0,
                last_active=max(s.end for s in segs),
            )
        )
    out.sort(key=lambda s: (-s.hours, s.name.casefold()))
    return out


def all_time(conn: sqlite3.Connection, cfg: Config) -> Period | None:
    tz = tz_of(cfg)
    earliest = repo.earliest_ingested(conn)
    if earliest is None:
        return None
    today = now_in(tz).date()
    return custom_period(min(earliest.astimezone(tz).date(), today), today, tz)


# --- report --------------------------------------------------------------------------------

EMPTY_MSG = {"vi": "Không có hoạt động trong kỳ {label}.", "en": "No activity in {label}."}


@dataclass
class ReportOutcome:
    period: Period
    lang: Lang
    path: Path | None = None
    data: ReportData | None = None
    report_id: int | None = None
    sent: bool = False

    def as_json(self) -> dict[str, Any]:
        d = self.data
        return {
            "path": None if self.path is None else str(self.path),
            "period": period_json(self.period, self.lang),
            "projects": [] if d is None else [s.ref.name for s in d.projects],
            "totals": {
                "projects": 0 if d is None else d.totals.projects,
                "sessions": 0 if d is None else d.totals.sessions,
                "hours": 0.0 if d is None else round(d.totals.hours, 2),
            },
            "summary": (
                d.summary.executive_summary if d is not None and d.summary is not None else None
            ),
            "llm": d is not None and d.llm,
            "sent": self.sent,
            "empty": self.path is None,
        }


def make_report(
    conn: sqlite3.Connection,
    cfg: Config,
    period: Period,
    ids: list[str] | None,
    names: list[str] | None,
    *,
    lang: Lang | None = None,
    llm: bool = True,
    out: Path | None = None,
) -> ReportOutcome:
    """Build and render a manual report (no PDF when the period has no activity)."""
    cfg = cfg.model_copy(deep=True)
    if lang is not None:
        cfg.report.language = lang
    outcome = ReportOutcome(period, cfg.report.language)
    if not project_stats(conn, cfg, period, ids):
        return outcome
    try:
        provider = _provider(cfg) if llm else None
        data = build_report(conn, cfg, period, ids, provider=provider)
    except ConsentRequired as e:
        raise CliError(str(e), 1) from None
    except LLMError as e:
        raise CliError(
            f"LLM failed: {e}\nTip: --no-llm builds a report without the LLM.", 2
        ) from None
    if not data.projects:
        return outcome
    path = out or default_output_dir(cfg) / report_filename(period, names)
    render_pdf(data, path)
    outcome.path, outcome.data = path, data
    outcome.report_id = repo.record_report(
        conn,
        schedule_name=None,
        kind="manual",
        period_start=period.start,
        period_end=period.end,
        projects=names,
        pdf_path=str(path),
        status="generated",
    )
    return outcome


def send_report(conn: sqlite3.Connection, cfg: Config, outcome: ReportOutcome) -> None:
    assert outcome.path is not None and outcome.data is not None and outcome.report_id is not None
    client = _telegram(cfg) if cfg.telegram.chat_id else None
    if client is None:
        raise CliError(
            f"PDF written to {outcome.path}, but Telegram is not configured "
            "(run `worklens init`, or set telegram.bot_token and telegram.chat_id).",
            1,
        )
    try:
        client.send_document(cfg.telegram.chat_id, outcome.path, report_caption(outcome.data))
    except (NotifyError, OSError) as e:
        repo.update_report_status(conn, outcome.report_id, "send_failed", error=str(e)[:300])
        raise CliError(f"PDF written to {outcome.path}, but sending failed: {e}", 2) from None
    repo.update_report_status(conn, outcome.report_id, "sent", sent_at=datetime.now(UTC))
    outcome.sent = True


def interactive_selection(
    conn: sqlite3.Connection, cfg: Config
) -> tuple[list[str] | None, list[str] | None, Period]:
    """questionary menu: projects active in the last 90 days, then the period."""
    import questionary

    tz = tz_of(cfg)
    today = now_in(tz).date()
    recent = project_stats(conn, cfg, custom_period(today - timedelta(days=89), today, tz))
    recent.sort(key=lambda s: s.last_active, reverse=True)
    ids: list[str] | None = None
    names: list[str] | None = None
    if recent:
        picked = questionary.checkbox(
            "Projects (space to toggle, enter to confirm; none = all)",
            choices=[
                questionary.Choice(
                    f"{s.name}  ({fmt_hours(s.hours, cfg.report.language)}, {s.sessions} sessions)",
                    s.id,
                )
                for s in recent
            ],
        ).ask()
        if picked is None:
            raise CliError("Cancelled.")
        if picked:
            ids = list(picked)
            names = [s.name for s in recent if s.id in picked]
    choice = questionary.select(
        "Period", choices=[*PERIOD_ARGS, "custom"], default="last-week"
    ).ask()
    if choice is None:
        raise CliError("Cancelled.")
    if choice != "custom":
        return ids, names, parse_period_arg(choice, now_in(tz), tz)

    def valid(text: str) -> bool | str:
        try:
            date.fromisoformat(text)
        except ValueError:
            return "YYYY-MM-DD"
        return True

    a = questionary.text("From (YYYY-MM-DD)", validate=valid).ask()
    b = questionary.text("To (YYYY-MM-DD, inclusive)", validate=valid).ask()
    if a is None or b is None:
        raise CliError("Cancelled.")
    try:
        return ids, names, custom_period(date.fromisoformat(a), date.fromisoformat(b), tz)
    except ValueError as e:
        raise CliError(str(e)) from None


# --- search --------------------------------------------------------------------------------


def run_search(
    conn: sqlite3.Connection,
    cfg: Config,
    query: str,
    *,
    project: str | None,
    type_: str | None,
    from_: str | None,
    to: str | None,
    limit: int,
) -> list[dict[str, Any]]:
    if type_ is not None and type_ not in ITEM_TYPES:
        raise CliError(f"--type must be one of: {', '.join(ITEM_TYPES)}")
    tz = tz_of(cfg)
    start = midnight(parse_date(from_, "--from"), tz) if from_ else None
    end = midnight(parse_date(to, "--to") + timedelta(days=1), tz) if to else None
    hits = search(conn, query, project=project, type=type_, start=start, end=end, limit=limit)
    return [
        {
            "project": h.project,
            "type": h.type,
            "title": h.title,
            "snippet": h.snippet,
            "from": h.period_start.astimezone(tz).date().isoformat(),
            "to": (h.period_end.astimezone(tz) - timedelta(days=1)).date().isoformat(),
        }
        for h in hits
    ]


# --- index ---------------------------------------------------------------------------------


def week_of(d: date, tz: ZoneInfo) -> Period:
    return last_complete_period("week", midnight(d + timedelta(days=7), tz), tz)


def rebuild_digests(
    conn: sqlite3.Connection, cfg: Config, from_: str | None, to: str | None
) -> int:
    """Re-run project digests for every week in range (cached inputs are reused)."""
    from worklens.digest.pipeline import build_project_digest
    from worklens.gitlog import default_author_emails
    from worklens.report.builder import redact_opts

    tz = tz_of(cfg)
    today = now_in(tz).date()
    earliest = repo.earliest_ingested(conn)
    if from_:
        first = parse_date(from_, "--from")
    elif earliest is not None:
        first = earliest.astimezone(tz).date()
    else:
        return 0
    last = parse_date(to, "--to") if to else today
    if last < first:
        raise CliError("--to is before --from.")
    try:
        provider = _provider(cfg)
    except LLMError as e:
        raise CliError(str(e), 1) from None
    weeks: list[Period] = []
    now = now_in(tz)
    p = week_of(first, tz)
    # complete weeks only: digests of a week still in progress would be redone anyway (A5)
    while p.start.date() <= last and p.end <= now:
        weeks.append(p)
        p = week_of(p.end.date(), tz)
    refs = [r for r in repo.list_projects(conn) if not _denied(r, cfg)]
    emails = cfg.git.author_emails or default_author_emails()
    built = 0
    jobs = [(w, r) for w in weeks for r in refs]
    with progress_bar("Rebuilding digests", stderr.is_terminal) as cb:
        for i, (w, ref) in enumerate(jobs, 1):
            try:
                d = build_project_digest(
                    conn,
                    provider,
                    ref,
                    w,
                    lang=cfg.report.language,
                    budget_tokens=cfg.llm.budget_tokens,
                    author_emails=emails,
                    redact_opts=redact_opts(cfg),
                )
            except LLMError as e:
                raise CliError(f"LLM failed: {e}", 2) from None
            built += d is not None
            if cb is not None:
                cb(i, len(jobs))
    return built


# --- schedules -----------------------------------------------------------------------------


def find_schedule(cfg: Config, name: str) -> ScheduleConfig:
    for s in cfg.schedules:
        if s.name == name:
            return s
    known = ", ".join(s.name for s in cfg.schedules) or "none"
    raise CliError(f"No schedule named {name!r} (known: {known}).")


def add_schedule(
    cfg: Config,
    name: str,
    period: str,
    at: str,
    weekday: str | None,
    day: int | None,
    month: int | None,
    projects: list[str],
) -> ScheduleConfig:
    if any(s.name == name for s in cfg.schedules):
        raise CliError(f"A schedule named {name!r} already exists.")
    if period == "week" and weekday is None:
        weekday = "mon"
    if period in ("month", "year") and day is None:
        day = 1
    if period == "year" and month is None:
        month = 1
    try:
        sched = ScheduleConfig(
            name=name,
            period=period,  # type: ignore[arg-type]  # validated by pydantic
            at=at,
            weekday=weekday,
            day=day,
            month=month,
            projects=projects,
            enabled=True,
            created_at=datetime.now(UTC),
        )
    except ValidationError as e:
        raise CliError(f"Invalid schedule: {_errors(e)}") from None
    cfg.schedules.append(sched)
    return sched


def schedule_json(s: ScheduleConfig) -> dict[str, Any]:
    return {
        "name": s.name,
        "period": s.period,
        "at": s.at,
        "weekday": s.weekday,
        "day": s.day,
        "month": s.month,
        "projects": s.projects,
        "enabled": s.enabled,
        "created_at": s.created_at.isoformat(),
    }


def next_due(
    conn: sqlite3.Connection, sched: ScheduleConfig, now: datetime, tz: ZoneInfo
) -> datetime | None:
    """When ``run-due`` will next deliver for ``sched`` (may be in the past = overdue)."""
    if not sched.enabled:
        return None
    last = last_complete_period(sched.period, now, tz)
    created = sched.created_at if sched.created_at.tzinfo else sched.created_at.astimezone()
    if last.end > created:
        row = repo.get_report_row(conn, sched.name, last.start, last.end)
        if row is None or row.status not in ("sent", "empty_sent"):
            return due_at(last, sched, tz)
    upcoming = periods_between(sched.period, now, now + timedelta(days=400), tz)
    return due_at(upcoming[0], sched, tz) if upcoming else None


def schedule_status(conn: sqlite3.Connection, cfg: Config) -> dict[str, Any]:
    name, mod = installer()
    try:
        text = str(mod.status())
    except Exception as e:  # status is informational only
        text = f"status unavailable: {type(e).__name__}"
    tz = tz_of(cfg)
    now = now_in(tz)
    rows = []
    for s in cfg.schedules:
        last = repo.last_report(conn, s.name)
        nd = next_due(conn, s, now, tz)
        rows.append(
            {
                "name": s.name,
                "enabled": s.enabled,
                "last_report": None
                if last is None
                else {
                    "from": last.period_start.astimezone(tz).date().isoformat(),
                    "to": (last.period_end.astimezone(tz) - timedelta(days=1)).date().isoformat(),
                    "status": last.status,
                },
                "next_due": None if nd is None else nd.isoformat(timespec="minutes"),
            }
        )
    return {"installer": name, "status": text, "schedules": rows}


def run_named(
    conn: sqlite3.Connection, cfg: Config, name: str, from_: str | None, to: str | None
) -> RunItem:
    sched = find_schedule(cfg, name)
    tz = tz_of(cfg)
    period = resolve_period(cfg, None, from_, to, default=None)
    if period is None:
        period = last_complete_period(sched.period, now_in(tz), tz)
    return run_schedule_period(
        cfg, conn, sched, period, provider_factory=_provider, telegram_factory=_telegram
    )


def run_due_now(cfg: Config, conn: sqlite3.Connection) -> RunSummary:
    return run_due(cfg, conn, provider_factory=_provider, telegram_factory=_telegram)


def run_due_start_failed(kind: str) -> None:
    """Log (and, if possible, notify) a ``run-due`` that could not start. Never raises."""
    from worklens.schedule.runner import report_start_failure

    try:
        report_start_failure(kind, notifier_factory=lambda: telegram_client(Config()))
    except Exception:  # last resort: the CLI already printed the error to stderr
        pass


def run_item_json(item: RunItem, lang: Lang) -> dict[str, Any]:
    return {"schedule": item.schedule, **period_json(item.period, lang), "status": item.status}


def install_scheduler() -> str:
    from worklens.schedule.installers import worklens_exe

    name, mod = installer()
    try:
        return f"{name}: {mod.install(worklens_exe())}"
    except InstallerError as e:
        raise CliError(f"Installing the {name} scheduler failed: {e}", 2) from None


def uninstall_scheduler() -> str:
    name, mod = installer()
    try:
        return f"{name}: {mod.uninstall()}"
    except InstallerError as e:
        raise CliError(f"Removing the {name} scheduler failed: {e}", 2) from None


# --- config --------------------------------------------------------------------------------

SECRET_KEYS: dict[str, SecretName] = {
    "telegram.bot_token": "telegram_token",
    "llm.anthropic.api_key": "anthropic_key",
    "anthropic.api_key": "anthropic_key",
    "llm.openai_compat.api_key": "openai_key",
    "openai_compat.api_key": "openai_key",
}
_SECRET_PATHS: dict[SecretName, tuple[str, ...]] = {
    "telegram_token": ("telegram", "bot_token"),
    "anthropic_key": ("llm", "anthropic", "api_key"),
    "openai_key": ("llm", "openai_compat", "api_key"),
}
_CONSENT_KEYS = ("llm.provider", "llm.openai_compat.base_url")
_NULL_WORDS = ("null", "none")


def _errors(e: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(x) for x in err['loc']) or 'value'}: {err['msg']}" for err in e.errors()
    )


def secret_status(cfg: Config, name: SecretName) -> str:
    src = secret_source(name, cfg)
    return "not set" if src is None else f"set ({src})"


def masked_config(cfg: Config) -> dict[str, Any]:
    data: dict[str, Any] = cfg.model_dump(mode="json")
    for name, path in _SECRET_PATHS.items():
        node = data
        for part in path[:-1]:
            node = node[part]
        node[path[-1]] = secret_status(cfg, name)
    pruned: dict[str, Any] = _prune(data)
    return pruned


def masked_toml(cfg: Config) -> str:
    return tomli_w.dumps(masked_config(cfg))


def _check_key(parts: list[str]) -> None:
    model: type[BaseModel] = Config
    for i, part in enumerate(parts):
        fields = model.model_fields
        if part not in fields:
            raise CliError(f"Unknown config key {'.'.join(parts)!r}.")
        ann = fields[part].annotation
        last = i == len(parts) - 1
        if last:
            if isinstance(ann, type) and issubclass(ann, BaseModel):
                raise CliError(f"{'.'.join(parts)!r} is a section; set one of its keys.")
            return
        if not (isinstance(ann, type) and issubclass(ann, BaseModel)):
            raise CliError(f"Unknown config key {'.'.join(parts)!r}.")
        model = ann


def _candidates(value: str) -> list[Any]:
    out: list[Any] = []
    if value.strip().lower() in _NULL_WORDS:
        out.append(None)
    out.append(value)
    try:
        out.append(json.loads(value))
    except ValueError:
        pass
    out.append([v.strip() for v in value.split(",") if v.strip()])
    return out


def _with_value(cfg: Config, parts: list[str], value: str) -> Config:
    error: ValidationError | None = None
    for cand in _candidates(value):
        data = cfg.model_dump(mode="python")
        node = data
        for part in parts[:-1]:
            node = node[part]
        node[parts[-1]] = cand
        try:
            return Config.model_validate(data)
        except ValidationError as e:
            error = error or e
    assert error is not None
    raise CliError(f"Invalid value for {'.'.join(parts)}: {_errors(error)}")


def consent_warning(cfg: Config) -> str:
    provider, base_url = consent_target(cfg)
    target = f"{provider} ({base_url})" if base_url else provider
    text = EXTERNAL_WARNING_VI if cfg.report.language == "vi" else EXTERNAL_WARNING_EN
    return text.format(target=target)


def set_config_value(
    cfg: Config, key: str, value: str, *, ask: Callable[[str], str]
) -> tuple[Config, str]:
    """Return (new config to save, message). ``ask`` shows a prompt and returns the answer.

    Secrets go to the keyring (config file only as fallback). Switching to an external
    LLM target requires typing the confirmation phrase; otherwise nothing is saved.
    """
    if key in SECRET_KEYS:
        name = SECRET_KEYS[key]
        new = cfg.model_copy(deep=True)
        where = set_secret(name, value, new)
        if where == "keyring":  # drop a stale copy from the file
            node: Any = new
            path = _SECRET_PATHS[name]
            for part in path[:-1]:
                node = getattr(node, part)
            setattr(node, path[-1], None)
            return new, f"{key} saved in the OS keyring."
        return new, f"{key} saved in the config file {config_path()} (keyring unavailable)."
    parts = key.split(".")
    if parts[0] == "schedules":
        raise CliError("Use `worklens schedule add/remove/enable/disable` to change schedules.")
    if key.startswith("llm.external_consent"):
        raise CliError("Consent is recorded by `worklens config set llm.provider <provider>`.")
    _check_key(parts)
    new = _with_value(cfg, parts, value)
    if key == "time.timezone" and new.time.timezone is not None:
        try:
            resolve_tz(new.time.timezone)
        except ValueError as e:
            raise CliError(str(e)) from None
    if key in _CONSENT_KEYS and new.llm.provider != "claude_cli" and not consent_valid(new):
        lang = new.report.language
        answer = ask(consent_warning(new) + "\n" + f"[{CONFIRM_PHRASE[lang]}]")
        if not confirmation_matches(answer, lang):
            raise CliError("Not confirmed; nothing was saved.")
        new = record_consent(new)
    shown = getattr_path(new, parts)
    return new, f"{key} = {shown!r}"


def getattr_path(cfg: Config, parts: list[str]) -> Any:
    node: Any = cfg
    for p in parts:
        node = getattr(node, p)
    return node


def edit_config() -> str:
    import click

    path = config_path()
    if not path.exists():
        save_config(load())
    click.edit(filename=str(path))
    load()  # raises CliError when the edit made it invalid
    return f"{path} is valid."


# --- notify / purge -----------------------------------------------------------------------

TEST_MSG = {"vi": "WorkLens: tin nhắn thử ✅", "en": "WorkLens: test message ✅"}


def notify_test(cfg: Config) -> str:
    client = _telegram(cfg) if cfg.telegram.chat_id else None
    if client is None:
        raise CliError("Telegram is not configured; run `worklens init`.")
    try:
        client.send_message(cfg.telegram.chat_id, TEST_MSG[cfg.report.language])
    except (NotifyError, OSError) as e:
        raise CliError(f"Sending failed: {e}", 2) from None
    return "Test message sent."


def purge(conn: sqlite3.Connection, cfg: Config, before: str, yes: bool) -> int:
    day = parse_date(before, "--before")
    if not yes:
        raise CliError(
            f"purge permanently deletes indexed data that ended before {day.isoformat()} "
            "(transcripts under the Claude directory are not touched). Re-run with --yes."
        )
    return repo.purge_before(conn, midnight(day, tz_of(cfg)))
