"""``run-due``: deliver every scheduled report whose period has ended (spec §6.12, G1, A4).

The OS scheduler calls ``worklens run-due`` hourly and at login/boot. Each run decides on
its own what is due: for every enabled schedule, every period that ended since the
schedule was created (and whose local ``at`` time has passed) without a delivered report
is built and sent, oldest first. The ``reports`` row keyed by
``(schedule_name, period_start, period_end)`` makes this idempotent, and is what makes
missed periods (machine off) get caught up instead of silently lost.

Nothing session-derived is ever put into a failure notice or the log: notices carry the
schedule name, period label and a fixed reason text only.
"""

from __future__ import annotations

import calendar
import fnmatch
import json
import logging
import os
import re
import shlex
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo

from worklens import config as config_mod
from worklens.config import Config, ScheduleConfig, default_output_dir
from worklens.ingest.incremental import ingest_incremental
from worklens.llm import ClaudeNotFound, ConsentRequired, LLMError, LLMProvider, get_provider
from worklens.llm.base import safe_error_text
from worklens.notify.telegram import CAPTION_LIMIT, NotifyError, TelegramClient
from worklens.periods import Lang, Period, periods_between, resolve_tz
from worklens.projects import is_denied_ref
from worklens.redact import redact_text
from worklens.report import build_report, render_pdf, report_filename
from worklens.report.i18n import fmt_hours, t
from worklens.report.model import ReportData
from worklens.schedule import lock
from worklens.secrets import get_secret
from worklens.store import repo

log = logging.getLogger(__name__)

LOG_MAX_BYTES = 1024 * 1024
LOG_BACKUPS = 5
SKIP_KEY = "schedule_skipped_until:{name}"
ANCHOR_KEY = "schedule_anchor:{name}"
# UTC end of the newest period up to which run-due has handled EVERY due period of this
# schedule (sent/empty_sent, or skipped by the catch-up limit), oldest first without gaps.
# A period ending at or before it is never re-sent, even if its report row no longer matches
# (time zone changed so the UTC bounds moved). Advanced only by run-due, never by a manual
# ``schedule run`` (which could otherwise hide older undelivered periods).
DELIVERED_KEY = "schedule_delivered_through:{name}:{period}"
# the same watermark as a local end date (ISO, exclusive): periods are compared by local dates
# too, so a time-zone change that moves period ends later in UTC is still recognised
DELIVERED_DATE_KEY = "schedule_delivered_through_date:{name}:{period}"
# one-time seed of the watermark from rows recorded before schema v3 (no local dates)
BACKFILL_KEY = "schedule_watermark_backfilled:{name}:{period}"
_DELIVERED = ("sent", "empty_sent")
ERROR_KEY = "run_error:{scope}"  # last notified run-level error kind; "" once a run succeeds
GLOBAL_SCOPE = "*"
# delivery target remembered outside the config (data dir), so a run that cannot read the
# config can still notify the user: {"chat_id", "lang", "notified": last start-error kind}
STATE_FILE = "run-due-state.json"
NOT_CONFIGURED = "telegram not configured"

_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_SENTENCE_END = re.compile(r"[.!?…](?=\s|$)")
_DONE = ("sent", "empty_sent", "send_failed")  # send_failed is retried by the resend step


class Notifier(Protocol):
    def send_document(self, chat_id: str, path: Path, caption: str) -> None: ...

    def send_message(self, chat_id: str, text: str) -> None: ...


@dataclass(frozen=True)
class RunItem:
    schedule: str
    period: Period
    status: str  # sent | empty_sent | send_failed | failed | skipped


@dataclass
class RunSummary:
    ran: list[RunItem] = field(default_factory=list)
    skipped: list[RunItem] = field(default_factory=list)
    failed: list[RunItem] = field(default_factory=list)


ProviderFactory = Callable[[Config], LLMProvider]
TelegramFactory = Callable[[Config], Notifier | None]
Ingest = Callable[[sqlite3.Connection, Config], object]


# --- due periods ------------------------------------------------------------------------


def due_at(period: Period, sched: ScheduleConfig, tz: ZoneInfo) -> datetime:
    """Local wall time at which ``period``'s report is due for ``sched``.

    Built from a local date and the ``at`` time (never timedelta on aware datetimes), so
    it stays at ``at`` across DST changes.
    """
    base = period.end.astimezone(tz).date()
    if sched.period == "week":
        target = _WEEKDAYS.index(sched.weekday or "mon")
        d = base + timedelta(days=(target - base.weekday()) % 7)
    elif sched.period == "month":
        d = _clamped(base.year, base.month, sched.day or 1)
    elif sched.period == "year":
        d = _clamped(base.year, min(max(sched.month or 1, 1), 12), sched.day or 1)
    else:
        d = base
    hh, mm = (int(x) for x in sched.at.split(":"))
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=tz)


def _clamped(year: int, month: int, day: int) -> date:
    return date(year, month, min(max(day, 1), calendar.monthrange(year, month)[1]))


def due_periods(
    sched: ScheduleConfig,
    now: datetime,
    tz: ZoneInfo,
    already_sent: Callable[[Period], bool],
    cap: int,
) -> tuple[list[Period], list[Period]]:
    """(periods to run, periods skipped), both oldest first.

    A period is due once it has ended and local time has reached its ``due_at``; periods
    are counted from ``sched.created_at``. Only the newest ``cap`` (at least 1) are run.
    """
    due = [
        p
        for p in periods_between(sched.period, sched.created_at, now, tz)
        if now >= due_at(p, sched, tz) and not already_sent(p)
    ]
    cap = max(1, cap)
    if len(due) <= cap:
        return due, []
    return due[-cap:], due[:-cap]


# --- messages ---------------------------------------------------------------------------

_MSG: dict[str, dict[str, str]] = {
    "vi": {
        "empty": "WorkLens «{name}»: Không có hoạt động trong kỳ {label}.",
        "totals": "{p} dự án · {s} phiên · {h}",
        "failed": (
            "⚠️ WorkLens «{name}»: không tạo được báo cáo cho {labels}.\n"
            "Nguyên nhân: {reason}\nWorkLens sẽ tự thử lại ở lần chạy sau."
        ),
        "skipped": (
            "⚠️ WorkLens «{name}»: đã bỏ qua {n} kỳ (vượt giới hạn chạy bù {cap} kỳ): "
            "{labels}.\nNếu cần, chạy: {command}"
        ),
        "run_error": (
            "⚠️ WorkLens «{name}»: lần chạy theo lịch gặp lỗi.\n"
            "Nguyên nhân: {reason}\nWorkLens sẽ tự thử lại ở lần chạy sau."
        ),
        "reason.timezone": (
            "múi giờ time.timezone không hợp lệ. Sửa bằng: worklens config set time.timezone "
            "<tên IANA, ví dụ Asia/Ho_Chi_Minh>"
        ),
        "reason.consent": (
            "chưa xác nhận đồng ý gửi dữ liệu tới nhà cung cấp LLM bên ngoài ({provider}). "
            "Chạy: worklens config set llm.provider {provider}"
        ),
        "reason.claude_missing": (
            "không tìm thấy lệnh `claude` (bộ lập lịch chạy với PATH tối giản). "
            "Đặt đường dẫn đầy đủ: worklens config set llm.claude_cli.path <đường dẫn tới claude>"
        ),
        "reason.llm": (
            "lỗi khi gọi LLM (hết thời gian chờ, CLI lỗi hoặc phản hồi JSON không hợp lệ). "
            "Xem chi tiết trong worklens.log."
        ),
        "reason.internal": "lỗi nội bộ ({kind}). Xem chi tiết trong worklens.log.",
        "start_failed": (
            "⚠️ WorkLens: lần chạy theo lịch không khởi động được ({what}). "
            "Không có báo cáo nào được gửi cho tới khi sửa xong. Chạy: worklens doctor"
        ),
        "what.config": "không đọc được tệp cấu hình",
        "what.other": "lỗi {kind}",
    },
    "en": {
        "empty": "WorkLens “{name}”: No activity in {label}.",
        "totals": "{p} project(s) · {s} session(s) · {h}",
        "failed": (
            "⚠️ WorkLens “{name}”: could not create the report for {labels}.\n"
            "Reason: {reason}\nWorkLens will retry on its next run."
        ),
        "skipped": (
            "⚠️ WorkLens “{name}”: skipped {n} period(s) (over the catch-up limit of {cap}): "
            "{labels}.\nIf needed, run: {command}"
        ),
        "run_error": (
            "⚠️ WorkLens “{name}”: the scheduled run hit an error.\n"
            "Reason: {reason}\nWorkLens will retry on its next run."
        ),
        "reason.timezone": (
            "time.timezone is not a valid time zone. Fix it with: worklens config set "
            "time.timezone <IANA name, e.g. Europe/Berlin>"
        ),
        "reason.consent": (
            "sending data to the external LLM provider ({provider}) has not been confirmed. "
            "Run: worklens config set llm.provider {provider}"
        ),
        "reason.claude_missing": (
            "the `claude` command was not found (schedulers run with a minimal PATH). "
            "Set its full path: worklens config set llm.claude_cli.path <path to claude>"
        ),
        "reason.llm": (
            "the LLM call failed (timeout, CLI error or invalid JSON reply). "
            "See worklens.log for details."
        ),
        "reason.internal": "internal error ({kind}). See worklens.log for details.",
        "start_failed": (
            "⚠️ WorkLens: the scheduled run could not start ({what}). "
            "No reports are sent until this is fixed. Run: worklens doctor"
        ),
        "what.config": "the config file could not be read",
        "what.other": "{kind} error",
    },
}


def _first_sentence(text: str, limit: int = 400) -> str:
    text = " ".join(text.split())
    m = _SENTENCE_END.search(text)
    out = text[: m.end()] if m else text
    return out if len(out) <= limit else out[: limit - 1] + "…"


def _reason(exc: BaseException, cfg: Config, lang: Lang) -> str:
    msg = _MSG[lang]
    if isinstance(exc, ConsentRequired):
        return msg["reason.consent"].format(provider=cfg.llm.provider)
    if isinstance(exc, ClaudeNotFound):
        return msg["reason.claude_missing"]
    if isinstance(exc, LLMError):
        return msg["reason.llm"]
    return msg["reason.internal"].format(kind=type(exc).__name__)


def _parse_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _dates(p: Period) -> str:
    return f"{p.start.date().isoformat()}..{(p.end - timedelta(days=1)).date().isoformat()}"


# --- logging ----------------------------------------------------------------------------


def _file_handler(path: Path) -> RotatingFileHandler:
    path.parent.mkdir(parents=True, exist_ok=True)
    h = RotatingFileHandler(path, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    h.setLevel(logging.INFO)
    return h


class _LogScope:
    """Attach the rotating log file to the ``worklens`` logger for one run (idempotent)."""

    def __init__(self, path: Path) -> None:
        self._logger = logging.getLogger("worklens")
        target = os.path.abspath(path)
        existing = [
            h
            for h in self._logger.handlers
            if isinstance(h, RotatingFileHandler) and h.baseFilename == target
        ]
        self._handler = None if existing else _file_handler(path)
        self._level = self._logger.level
        if self._handler is not None:
            self._logger.addHandler(self._handler)
        if self._logger.getEffectiveLevel() > logging.INFO:
            self._logger.setLevel(logging.INFO)

    def close(self) -> None:
        self._logger.setLevel(self._level)
        if self._handler is not None:
            self._logger.removeHandler(self._handler)
            self._handler.close()


# --- run --------------------------------------------------------------------------------


def default_telegram_factory(cfg: Config) -> Notifier | None:
    """A Telegram client when a bot token is available (env/keyring/config), else None."""
    token = get_secret("telegram_token", cfg)
    if not token:
        return None
    return TelegramClient(
        token, redact_opts=(tuple(cfg.redact.extra_patterns), cfg.redact.redact_emails)
    )


def run_due(
    cfg: Config,
    conn: sqlite3.Connection,
    *,
    now: datetime | None = None,
    provider_factory: ProviderFactory = get_provider,
    telegram_factory: TelegramFactory = default_telegram_factory,
    ingest: Ingest = ingest_incremental,
    data_dir: Path | None = None,
) -> RunSummary:
    """Ingest, then deliver all due reports of every enabled schedule.

    Returns immediately with an empty summary if another run holds the lock. Errors of
    one schedule are logged (and notified) and never stop the others or propagate.
    """
    ddir = Path(data_dir) if data_dir is not None else config_mod.data_dir()
    scope = _LogScope(ddir / "logs" / "worklens.log")
    try:
        with lock.acquire(ddir / "run.lock") as held:
            if not held:
                log.info("run-due: another run in progress; exiting")
                return RunSummary()
            moment = now or datetime.now(UTC)
            if moment.tzinfo is None:
                moment = moment.astimezone()
            remember_target(ddir, cfg)
            return _Run(cfg, conn, moment, provider_factory, telegram_factory).run(ingest)
    finally:
        scope.close()


# --- start-up failures (config unreadable...) ---------------------------------------------


def _read_state(ddir: Path) -> dict[str, str]:
    try:
        raw = json.loads((ddir / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in raw.items() if isinstance(v, str)} if isinstance(raw, dict) else {}


def _write_state(ddir: Path, state: dict[str, str]) -> None:
    if _read_state(ddir) == state:
        return
    try:
        ddir.mkdir(parents=True, exist_ok=True)
        tmp = ddir / (STATE_FILE + ".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        if os.name != "nt":  # holds the chat id: private, like the config file
            tmp.chmod(0o600)
        tmp.replace(ddir / STATE_FILE)
    except OSError as e:
        log.warning("run-due: cannot write %s (%s)", STATE_FILE, type(e).__name__)


def remember_target(ddir: Path, cfg: Config) -> None:
    """After a run that read the config: remember chat id + language, reset the notice."""
    _write_state(ddir, {"chat_id": cfg.telegram.chat_id or "", "lang": cfg.report.language,
                        "notified": ""})  # fmt: skip


def report_start_failure(
    kind: str,
    *,
    data_dir: Path | None = None,
    notifier_factory: Callable[[], Notifier | None] = lambda: None,
) -> None:
    """``run-due`` could not even start (``kind``: ``config`` = config file unreadable, else
    the exception type). Logs to ``<data_dir>/logs/worklens.log`` — the scheduler discards
    stderr — and, once per kind until a run succeeds, sends a content-free Telegram notice
    when a bot token (env/keyring) and a remembered chat id are available."""
    ddir = Path(data_dir) if data_dir is not None else config_mod.data_dir()
    scope = _LogScope(ddir / "logs" / "worklens.log")
    try:
        what = "the config file could not be read" if kind == "config" else f"{kind} error"
        log.error("run-due: cannot start: %s; run `worklens doctor`", what)
        state = _read_state(ddir)
        chat = state.get("chat_id", "")
        if not chat or state.get("notified") == kind:
            return
        lang: Lang = "en" if state.get("lang") == "en" else "vi"
        msg = _MSG[lang]
        label = msg["what.config"] if kind == "config" else msg["what.other"].format(kind=kind)
        try:
            notifier = notifier_factory()
        except Exception as e:
            log.error("run-due: telegram client unavailable (%s)", type(e).__name__)
            return
        if notifier is None:
            log.warning("start-failure notice not sent: %s", NOT_CONFIGURED)
            return
        try:
            notifier.send_message(chat, msg["start_failed"].format(what=label))
        except (NotifyError, OSError) as e:
            log.warning("notice not sent: %s", safe_error_text(f"{type(e).__name__}: {e}"))
            return
        _write_state(ddir, {**state, "notified": kind})
    finally:
        scope.close()


def report_caption(data: ReportData) -> str:
    """Telegram caption: title + period, totals, first sentence of the summary (redacted)."""
    lang = data.lang
    lines = [
        f"{t('title', lang)} · {data.period.label(lang)}",
        _MSG[lang]["totals"].format(
            p=data.totals.projects, s=data.totals.sessions, h=fmt_hours(data.totals.hours, lang)
        ),
    ]
    if data.summary is not None and data.summary.executive_summary.strip():
        lines.append(_first_sentence(data.summary.executive_summary))
    text = redact_text(
        "\n".join(lines),
        extra_patterns=data.redact.extra_patterns,
        redact_emails=data.redact.redact_emails,
    )
    return text if len(text) <= CAPTION_LIMIT else text[: CAPTION_LIMIT - 1] + "…"


def run_schedule_period(
    cfg: Config,
    conn: sqlite3.Connection,
    sched: ScheduleConfig,
    period: Period,
    *,
    now: datetime | None = None,
    provider_factory: ProviderFactory = get_provider,
    telegram_factory: TelegramFactory = default_telegram_factory,
    ingest: Ingest = ingest_incremental,
    data_dir: Path | None = None,
) -> RunItem:
    """``schedule run NAME``: build and send ``sched``'s report for ``period`` right now.

    Recorded like a scheduled run (kind ``scheduled``, keyed by schedule and period); an
    existing row for the same period is updated and the report is re-sent even if it was
    delivered before. Runs under the ``run-due`` lock; returns status ``skipped`` when
    another run holds it. A failure notice is sent like in ``run-due``.
    """
    ddir = Path(data_dir) if data_dir is not None else config_mod.data_dir()
    scope = _LogScope(ddir / "logs" / "worklens.log")
    try:
        with lock.acquire(ddir / "run.lock") as held:
            if not held:
                return RunItem(sched.name, period, "skipped")
            moment = now or datetime.now(UTC)
            r = _Run(cfg, conn, moment, provider_factory, telegram_factory)
            r.tz = period.start.tzinfo if isinstance(period.start.tzinfo, ZoneInfo) else r.tz
            r.notifier = r._make_notifier()
            try:
                ingest(conn, cfg)
            except Exception as e:
                log.error("schedule run: ingest failed (%s); using stored data", type(e).__name__)
            failed: list[tuple[Period, BaseException]] = []
            existing = r._find_row(sched, period)
            r._process(sched, period, existing, failed)
            if failed:
                r._notice(
                    _MSG[r.lang]["failed"].format(
                        name=sched.name,
                        labels=period.label(r.lang),
                        reason=_reason(failed[0][1], cfg, r.lang),
                    )
                )
            items = r.summary.ran + r.summary.failed
            return items[-1] if items else RunItem(sched.name, period, "failed")
    finally:
        scope.close()


class _Run:
    def __init__(
        self,
        cfg: Config,
        conn: sqlite3.Connection,
        now: datetime,
        provider_factory: ProviderFactory,
        telegram_factory: TelegramFactory,
    ) -> None:
        self.cfg = cfg
        self.conn = conn
        self.now = now
        self.lang: Lang = cfg.report.language
        self.provider_factory = provider_factory
        self.telegram_factory = telegram_factory
        self.chat_id = cfg.telegram.chat_id or ""
        self.notifier: Notifier | None = None
        self.summary = RunSummary()
        self.tz: ZoneInfo = ZoneInfo("UTC")

    # -- top level ----------------------------------------------------------------------

    def run(self, ingest: Ingest) -> RunSummary:
        log.info("run-due: start")
        self.notifier = self._make_notifier()
        try:
            self.tz = resolve_tz(self.cfg.time.timezone)
        except ValueError as e:
            log.error("run-due: %s", e)
            self._run_error(GLOBAL_SCOPE, "timezone", _MSG[self.lang]["reason.timezone"])
            return self.summary
        self._run_ok(GLOBAL_SCOPE)
        try:
            ingest(self.conn, self.cfg)
        except Exception as e:
            log.error("run-due: ingest failed (%s); using stored data", type(e).__name__)
        for sched in self.cfg.schedules:
            if not sched.enabled:
                continue
            try:
                self._schedule(sched)
            except Exception as e:
                log.error(
                    "schedule %s: unexpected error %s: %s",
                    sched.name,
                    type(e).__name__,
                    safe_error_text(str(e)),
                )
                log.debug("schedule %s: traceback", sched.name, exc_info=True)
                self._run_error(sched.name, type(e).__name__, _reason(e, self.cfg, self.lang))
            else:
                self._run_ok(sched.name)
        s = self.summary
        log.info("run-due: done (ran=%d failed=%d skipped=%d)",
                 len(s.ran), len(s.failed), len(s.skipped))  # fmt: skip
        return s

    def _run_error(self, scope: str, kind: str, reason: str) -> None:
        """Notify a run-level error once per (scope, kind) until a run of that scope succeeds."""
        key = ERROR_KEY.format(scope=scope)
        try:
            if repo.get_meta(self.conn, key) == kind:
                return
            repo.set_meta(self.conn, key, kind)
        except sqlite3.Error as e:
            log.error("run-due: cannot record error state (%s)", type(e).__name__)
        name = "run-due" if scope == GLOBAL_SCOPE else scope
        self._notice(_MSG[self.lang]["run_error"].format(name=name, reason=reason))

    def _run_ok(self, scope: str) -> None:
        key = ERROR_KEY.format(scope=scope)
        try:
            if repo.get_meta(self.conn, key):
                repo.set_meta(self.conn, key, "")
        except sqlite3.Error as e:
            log.error("run-due: cannot reset error state (%s)", type(e).__name__)

    def _make_notifier(self) -> Notifier | None:
        if not self.chat_id:
            return None
        try:
            return self.telegram_factory(self.cfg)
        except Exception as e:
            log.error("run-due: telegram client unavailable (%s)", type(e).__name__)
            return None

    # -- one schedule -------------------------------------------------------------------

    def _schedule(self, sched: ScheduleConfig) -> None:
        newly_failed: list[tuple[Period, BaseException]] = []

        # a. retry deliveries that failed on an earlier run (only if we can send now)
        if self.notifier is not None:
            for row in repo.reports_with_status(self.conn, sched.name, "send_failed"):
                period = self._row_period(row, sched)
                self._resend(sched, period, row, newly_failed)

        # b. due periods, oldest first
        mark = self._skip_mark(sched)
        self._backfill_watermark(sched)
        delivered = self._delivered_through(sched)
        delivered_date = self._delivered_through_date(sched)

        def handled(p: Period) -> bool:
            if mark is not None and p.end <= mark:
                return True
            row = self._find_row(sched, p)
            if row is not None:
                return row.status in _DONE  # an undelivered row (failed...) is retried
            if delivered is not None and p.end <= delivered:
                return True
            return delivered_date is not None and self._local_dates(p)[1] <= delivered_date

        anchored = sched.model_copy(update={"created_at": self._anchor(sched)})
        run, skipped = due_periods(anchored, self.now, self.tz, handled, self.cfg.catch_up_max)
        if skipped:
            repo.set_meta(
                self.conn,
                SKIP_KEY.format(name=sched.name),
                max(p.end for p in skipped).astimezone(UTC).isoformat(),
            )
            for p in skipped:
                log.warning("schedule %s: period %s skipped (catch-up limit)",
                            sched.name, _dates(p))  # fmt: skip
                self.summary.skipped.append(RunItem(sched.name, p, "skipped"))
        for p in run:
            self._process(sched, p, self._find_row(sched, p), newly_failed)
        self._advance_watermark(sched, anchored.created_at)

        # c. notices: one per kind per schedule
        if newly_failed:
            msg = _MSG[self.lang]["failed"].format(
                name=sched.name,
                labels=", ".join(p.label(self.lang) for p, _ in newly_failed),
                reason=_reason(newly_failed[0][1], self.cfg, self.lang),
            )
            self._notice(msg)
        if skipped:
            first = skipped[0].start.date().isoformat()
            last = (skipped[-1].end - timedelta(days=1)).date().isoformat()
            command = f"worklens schedule run {shlex.quote(sched.name)} --from {first} --to {last}"
            self._notice(
                _MSG[self.lang]["skipped"].format(
                    name=sched.name,
                    n=len(skipped),
                    cap=max(1, self.cfg.catch_up_max),
                    labels=", ".join(p.label(self.lang) for p in skipped),
                    command=command,
                )
            )

    def _row_period(self, row: repo.ReportRow, sched: ScheduleConfig) -> Period:
        return Period(
            row.period_start.astimezone(self.tz), row.period_end.astimezone(self.tz), sched.period
        )

    def _anchor(self, sched: ScheduleConfig) -> datetime:
        """Start of catch-up: min(first time this schedule was seen, ``created_at``).

        ``created_at`` defaults to "now" whenever the config lacks it (hand-written TOML,
        no config file), which would make every period start after it; the persisted
        first-seen anchor keeps those schedules working.
        """
        created = sched.created_at
        if created.tzinfo is None:
            created = created.astimezone()
        key = ANCHOR_KEY.format(name=sched.name)
        stored = _parse_dt(repo.get_meta(self.conn, key))
        if stored is None:
            log.warning("schedule %s: first seen; catch-up anchored at %s",
                        sched.name, created.astimezone(UTC).isoformat())  # fmt: skip
            repo.set_meta(self.conn, key, created.astimezone(UTC).isoformat())
            return created
        if created < stored:
            repo.set_meta(self.conn, key, created.astimezone(UTC).isoformat())
            return created
        return stored

    def _local_dates(self, p: Period) -> tuple[str, str]:
        return (
            p.start.astimezone(self.tz).date().isoformat(),
            p.end.astimezone(self.tz).date().isoformat(),
        )

    def _find_row(self, sched: ScheduleConfig, p: Period) -> repo.ReportRow | None:
        """The report row of ``p``: by exact UTC bounds, else by its local dates (the time
        zone may have changed since it was recorded)."""
        row = repo.get_report_row(self.conn, sched.name, p.start, p.end)
        if row is None:
            row = repo.get_report_row_by_local_dates(self.conn, sched.name, *self._local_dates(p))
        return row

    def _delivered_through(self, sched: ScheduleConfig) -> datetime | None:
        key = DELIVERED_KEY.format(name=sched.name, period=sched.period)
        return _parse_dt(repo.get_meta(self.conn, key))

    def _delivered_through_date(self, sched: ScheduleConfig) -> str | None:
        key = DELIVERED_DATE_KEY.format(name=sched.name, period=sched.period)
        return repo.get_meta(self.conn, key) or None

    def _set_watermark(self, sched: ScheduleConfig, end: datetime, local_end: str) -> None:
        key = DELIVERED_KEY.format(name=sched.name, period=sched.period)
        repo.set_meta(self.conn, key, end.astimezone(UTC).isoformat())
        key = DELIVERED_DATE_KEY.format(name=sched.name, period=sched.period)
        repo.set_meta(self.conn, key, local_end)

    def _advance_watermark(self, sched: ScheduleConfig, anchor: datetime) -> None:
        """Move the watermark over the contiguous run of handled due periods (oldest first):
        it stops at the first due period that is not delivered or skipped."""
        current = self._delivered_through(sched)
        current_date = self._delivered_through_date(sched)
        mark = self._skip_mark(sched)
        new: Period | None = None
        for p in periods_between(sched.period, anchor, self.now, self.tz):
            if (current is not None and p.end <= current) or (
                current_date is not None and self._local_dates(p)[1] <= current_date
            ):
                continue
            if self.now < due_at(p, sched, self.tz):
                break
            if not (mark is not None and p.end <= mark):
                row = self._find_row(sched, p)
                if row is None or row.status not in _DELIVERED:
                    break
            new = p
        if new is not None:
            self._set_watermark(sched, new.end, self._local_dates(new)[1])

    def _backfill_watermark(self, sched: ScheduleConfig) -> None:
        """First run after the v3 upgrade: seed the watermark from the delivered rows recorded
        before local dates existed, so a time-zone change right after upgrading cannot make
        them look undelivered."""
        flag = BACKFILL_KEY.format(name=sched.name, period=sched.period)
        if repo.get_meta(self.conn, flag):
            return
        if self._delivered_through(sched) is None:
            legacy = repo.max_legacy_delivered_end(self.conn, sched.name)
            if legacy is not None:
                # the zone it was recorded in is unknown; a period ends at local midnight, so
                # the nearest UTC midnight gives its local date (offsets up to ±12 h)
                local_end = (legacy.astimezone(UTC) + timedelta(hours=12)).date().isoformat()
                self._set_watermark(sched, legacy, local_end)
        repo.set_meta(self.conn, flag, "1")

    def _skip_mark(self, sched: ScheduleConfig) -> datetime | None:
        return _parse_dt(repo.get_meta(self.conn, SKIP_KEY.format(name=sched.name)))

    def _record(self, sched: ScheduleConfig, period: Period, status: str) -> None:
        item = RunItem(sched.name, period, status)
        (self.summary.failed if status == "failed" else self.summary.ran).append(item)
        log.info("schedule %s: period %s -> %s", sched.name, _dates(period), status)

    # -- one period ---------------------------------------------------------------------

    def _resend(
        self,
        sched: ScheduleConfig,
        period: Period,
        row: repo.ReportRow,
        newly_failed: list[tuple[Period, BaseException]],
    ) -> None:
        pdf = Path(row.pdf_path) if row.pdf_path else None
        if pdf is not None and pdf.is_file():
            caption = f"{t('title', self.lang)} · {period.label(self.lang)}"
            status = self._deliver(
                row.id, lambda n: n.send_document(self.chat_id, pdf, caption), "sent"
            )
            self._record(sched, period, status)
        else:  # no PDF (empty period, or the file was removed): rebuild and send
            self._process(sched, period, row, newly_failed)

    def _process(
        self,
        sched: ScheduleConfig,
        period: Period,
        row: repo.ReportRow | None,
        newly_failed: list[tuple[Period, BaseException]],
    ) -> None:
        if row is None:
            rid = repo.record_report(
                self.conn,
                schedule_name=sched.name,
                kind="scheduled",
                period_start=period.start,
                period_end=period.end,
                projects=sched.projects or None,
                pdf_path=None,
                status="generated",
                local_dates=self._local_dates(period),
            )
            previous: str | None = None
        else:
            rid, previous = row.id, row.status

        try:
            ids, names = self._projects(sched)
            if not self._has_activity(period, ids):  # empty period: no LLM, no provider
                self._record(sched, period, self._deliver_empty(rid, sched, period))
                return
            provider = self.provider_factory(self.cfg)
            data = build_report(self.conn, self.cfg, period, ids, provider=provider, now=self.now)
            if not data.projects:
                self._record(sched, period, self._deliver_empty(rid, sched, period))
                return
            out = default_output_dir(self.cfg) / report_filename(period, names)
            render_pdf(data, out)
        except Exception as e:
            error = safe_error_text(f"{type(e).__name__}: {e}")
            repo.update_report_status(self.conn, rid, "failed", error=error)
            log.error("schedule %s: period %s failed: %s", sched.name, _dates(period), error)
            if previous != "failed":
                newly_failed.append((period, e))
            self._record(sched, period, "failed")
            return

        repo.update_report_status(self.conn, rid, "generated", pdf_path=str(out))
        caption = self._caption(data)
        status = self._deliver(rid, lambda n: n.send_document(self.chat_id, out, caption), "sent")
        self._record(sched, period, status)

    def _projects(self, sched: ScheduleConfig) -> tuple[list[str] | None, list[str] | None]:
        """Project ids/names selected by ``sched.projects`` (names, ids or globs); None = all."""
        if not sched.projects:
            return None, None
        refs = [
            r
            for r in repo.list_projects(self.conn)
            if any(w in (r.name, r.id) or fnmatch.fnmatchcase(r.name, w) for w in sched.projects)
        ]
        return [r.id for r in refs], [r.name for r in refs] or list(sched.projects)

    def _has_activity(self, period: Period, ids: list[str] | None) -> bool:
        """Whether any selected, non-denied project has activity in ``period`` (as the builder
        counts it: segments overlapping the period)."""
        deny = self.cfg.projects.deny_projects
        for ref in repo.list_projects(self.conn):
            if ids is not None and ref.id not in ids:
                continue
            if is_denied_ref(ref, deny):
                continue
            if repo.segments_in(self.conn, period.start, period.end, ref.id):
                return True
        return False

    def _deliver_empty(self, rid: int, sched: ScheduleConfig, period: Period) -> str:
        if not self.cfg.notify.send_empty:
            repo.update_report_status(self.conn, rid, "empty_sent")
            return "empty_sent"
        text = _MSG[self.lang]["empty"].format(name=sched.name, label=period.label(self.lang))
        return self._deliver(rid, lambda n: n.send_message(self.chat_id, text), "empty_sent")

    def _deliver(self, rid: int, send: Callable[[Notifier], None], success: str) -> str:
        if self.notifier is None:
            repo.update_report_status(self.conn, rid, "send_failed", error=NOT_CONFIGURED)
            return "send_failed"
        try:
            send(self.notifier)
        except (NotifyError, OSError) as e:
            error = safe_error_text(f"{type(e).__name__}: {e}")
            repo.update_report_status(self.conn, rid, "send_failed", error=error)
            log.warning("report %d: delivery failed: %s", rid, error)
            return "send_failed"
        repo.update_report_status(self.conn, rid, success, sent_at=self.now)
        return success

    def _caption(self, data: ReportData) -> str:
        return report_caption(data)

    def _notice(self, text: str) -> None:
        if self.notifier is None:
            log.warning("notice not sent: %s", NOT_CONFIGURED)
            return
        try:
            self.notifier.send_message(self.chat_id, text)
        except (NotifyError, OSError) as e:
            log.warning("notice not sent: %s", safe_error_text(f"{type(e).__name__}: {e}"))
