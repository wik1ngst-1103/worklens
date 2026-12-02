"""LLM digest pipeline: project digests per period, cached, map-reduced and evidence-checked.

Privacy (A2): prompts carry a projection of each brief WITHOUT its ``project_id`` (an
absolute path); every string goes through :func:`redact_text` and a literal project-root
scrub, and the rendered user prompt is redacted once more. LLM output is redacted again
before it is stored or indexed. Anti-fabrication (A1): entries without evidence that
exists in the input are dropped (:func:`validate_evidence`). Cost (A5): results are
cached by the exact input, long periods reuse cached child digests (month <- weeks,
year <- months) and oversized inputs are split and merged.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
from functools import lru_cache
from importlib import resources
from typing import Any, TypeVar

import jinja2
from pydantic import BaseModel, ValidationError

from worklens import gitlog
from worklens.digest.brief import SessionBrief
from worklens.digest.schema import (
    PERIOD_SUMMARY_JSON_SCHEMA,
    PROJECT_DIGEST_JSON_SCHEMA,
    PeriodSummary,
    ProjectDigest,
)
from worklens.llm.base import LLMError, LLMProvider
from worklens.periods import Lang, Period
from worklens.projects import ProjectRef
from worklens.redact import redact_text
from worklens.store import repo

# Bump whenever prompts or the schema change: cache keys include it.
PROMPT_VERSION = "1"

LANGUAGE_NAMES: dict[str, str] = {"vi": "Tiếng Việt", "en": "English"}

_RETRY_NOTE = (
    "\n\nYour previous answer could not be used: {error}\n"
    "Return ONLY valid JSON matching the schema."
)
_MAX_ERROR_CHARS = 1000

_FENCE_RE = re.compile(r"```(?:json|JSON)?[ \t]*\r?\n?(.*?)```", re.DOTALL)
# "[REDACTED]" may sit inside a URL (redacted query values); keep it so citations match.
_URL_RE = re.compile(r"https?://(?:\[REDACTED\]|[^\s\"'<>()\[\]{}])+")
_HEX_RE = re.compile(r"[0-9a-f]{7,40}")
_EVIDENCE_LABEL_RE = re.compile(r"^(?:commit|sha|session(?:_id)?|url)\s*[:#]?\s+", re.IGNORECASE)

M = TypeVar("M", bound=BaseModel)


@dataclass(frozen=True)
class RedactOpts:
    """User redaction settings (``cfg.redact``) applied to prompts and LLM output."""

    extra_patterns: tuple[str, ...] = ()
    redact_emails: bool = False


# --- templates ------------------------------------------------------------------------------


def _load_template(name: str) -> str:
    return resources.files("worklens.digest").joinpath("prompts", name).read_text("utf-8")


@lru_cache(maxsize=1)
def _env() -> jinja2.Environment:
    return jinja2.Environment(
        loader=jinja2.FunctionLoader(_load_template),
        autoescape=False,
        undefined=jinja2.StrictUndefined,
    )


def _render(name: str, **ctx: Any) -> str:
    return _env().get_template(name).render(**ctx)


def _schema_text(schema: dict[str, Any]) -> str:
    return json.dumps(schema, ensure_ascii=False, separators=(",", ":"))


def _data_json(obj: Any) -> str:
    """JSON for a delimited data block; ``</`` is escaped so data cannot close the block."""
    return json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")


def _tokens(text: str) -> int:
    """Conservative token estimate: UTF-8 bytes / 4 (accented Vietnamese counts more)."""
    return len(text.encode("utf-8")) // 4


# --- parsing -------------------------------------------------------------------------------


class _ParseError(Exception):
    pass


def _json_candidates(raw: str) -> list[str]:
    """Fenced block first, then the first-``{``-to-last-``}`` span (a ``` inside a JSON
    string ends the fence match early, so the span is always tried as well)."""
    out: list[str] = []
    m = _FENCE_RE.search(raw)
    if m and "{" in m.group(1):
        out.append(m.group(1).strip())
    start, end = raw.find("{"), raw.rfind("}")
    if start >= 0 and end > start and raw[start : end + 1] not in out:
        out.append(raw[start : end + 1])
    if not out:
        raise _ParseError("no JSON object found in the answer")
    return out


def _validation_summary(e: ValidationError) -> str:
    # include_input=False: never echo model output (it may derive from the prompt).
    errs = e.errors(include_input=False, include_url=False, include_context=False)
    parts = [f"{'.'.join(str(x) for x in err['loc']) or '<root>'}: {err['msg']}" for err in errs]
    more = f" (+{len(parts) - 10} more)" if len(parts) > 10 else ""
    return "schema validation failed: " + "; ".join(parts[:10]) + more


def _parse(raw: str, model: type[M]) -> M:
    data: Any = None
    first_error: json.JSONDecodeError | None = None
    for text in _json_candidates(raw):
        try:
            data = json.loads(text)
            break
        except json.JSONDecodeError as e:
            first_error = first_error or e
    else:
        assert first_error is not None
        err = first_error
        raise _ParseError(f"invalid JSON ({err.msg} at line {err.lineno} column {err.colno})")
    if not isinstance(data, dict):
        raise _ParseError("the answer is not a JSON object")
    try:
        return model.model_validate(data)
    except ValidationError as e:
        raise _ParseError(_validation_summary(e)) from None


def _ask(
    provider: LLMProvider, system: str, user: str, model: type[M], schema: dict[str, Any]
) -> M:
    """One completion parsed into ``model``; one retry with the error; then ``LLMError``."""
    raw = provider.complete(system, user, json_schema=schema)
    try:
        return _parse(raw, model)
    except _ParseError as e:
        error = redact_text(str(e))[:_MAX_ERROR_CHARS]
    raw = provider.complete(system, user + _RETRY_NOTE.format(error=error), json_schema=schema)
    try:
        return _parse(raw, model)
    except _ParseError as e:
        msg = redact_text(str(e))[:_MAX_ERROR_CHARS]
        raise LLMError(f"invalid JSON from LLM after retry: {msg}") from None


def _redact_tree(obj: Any, red: Callable[[str], str]) -> Any:
    if isinstance(obj, str):
        return red(obj)
    if isinstance(obj, list):
        return [_redact_tree(x, red) for x in obj]
    if isinstance(obj, dict):
        return {k: _redact_tree(v, red) for k, v in obj.items()}
    return obj


def _redact_model(m: M, red: Callable[[str], str]) -> M:
    return type(m).model_validate(_redact_tree(m.model_dump(), red))


# --- evidence ------------------------------------------------------------------------------


def _evidence_matcher(valid_ids: set[str]) -> Callable[[str], bool]:
    exact = {v.strip().lower().rstrip("/") for v in valid_ids if v.strip()}
    hexes = [v.lower() for v in exact if _HEX_RE.fullmatch(v)]

    def ok(e: str) -> bool:
        s = _EVIDENCE_LABEL_RE.sub("", e.strip()).lower().rstrip("/")
        if not s:
            return False
        if s in exact:
            return True
        if _HEX_RE.fullmatch(s):
            return any(h.startswith(s) or s.startswith(h) for h in hexes)
        return False

    return ok


def validate_evidence(d: ProjectDigest, valid_ids: set[str]) -> ProjectDigest:
    """Drop features/bugfixes/research without evidence found in ``valid_ids`` (A1).

    ``valid_ids`` holds session ids, commit shas (cited prefixes of >= 7 hex chars match)
    and URLs from the briefs. Unsupported evidence values and unknown ``sessions`` are
    removed; an entry left with no evidence is dropped.
    """
    ok = _evidence_matcher(valid_ids)
    features = []
    for f in d.features:
        ev = [e for e in f.evidence if ok(e)]
        if ev:
            sessions = [s for s in f.sessions if ok(s) and not _HEX_RE.fullmatch(s.strip())]
            features.append(f.model_copy(update={"evidence": ev, "sessions": sessions}))
    bugfixes = [
        b.model_copy(update={"evidence": ev})
        for b in d.bugfixes
        if (ev := [e for e in b.evidence if ok(e)])
    ]
    research = [
        r.model_copy(update={"evidence": ev})
        for r in d.research
        if (ev := [e for e in r.evidence if ok(e)])
    ]
    return d.model_copy(update={"features": features, "bugfixes": bugfixes, "research": research})


# --- inputs --------------------------------------------------------------------------------


@dataclass(frozen=True)
class _BriefIn:
    start: datetime
    end: datetime
    session_id: str
    obj: dict[str, Any]
    urls: frozenset[str]


@dataclass(frozen=True)
class _CommitIn:
    ts: datetime
    sha: str
    obj: dict[str, Any]


@dataclass(frozen=True)
class _Inputs:
    briefs: tuple[_BriefIn, ...] = ()
    commits: tuple[_CommitIn, ...] = ()
    hash: str = field(init=False)

    def __post_init__(self) -> None:
        blob = json.dumps(
            {"briefs": [b.obj for b in self.briefs], "commits": [c.obj for c in self.commits]},
            ensure_ascii=False,
            sort_keys=True,
        )
        object.__setattr__(self, "hash", hashlib.sha256(blob.encode("utf-8")).hexdigest())

    @property
    def valid_ids(self) -> set[str]:
        ids = {b.session_id for b in self.briefs} | {c.sha for c in self.commits}
        for b in self.briefs:
            ids |= b.urls
        return ids

    def briefs_json(self) -> str:
        return _data_json([b.obj for b in self.briefs])

    def commits_json(self) -> str:
        return _data_json([c.obj for c in self.commits])


@dataclass(frozen=True)
class _Ctx:
    conn: sqlite3.Connection
    provider: LLMProvider
    project: ProjectRef
    lang: Lang
    budget: int
    author_emails: tuple[str, ...]
    opts: RedactOpts

    @property
    def root(self) -> str | None:
        pid = self.project.id
        return None if not pid or pid.startswith("alias:") else pid

    def red(self, text: str) -> str:
        text = redact_text(
            text,
            project_root=self.root,
            extra_patterns=self.opts.extra_patterns,
            redact_emails=self.opts.redact_emails,
        )
        root = self.root
        if root and root in text:  # roots outside the known path prefixes
            esc = re.escape(root)
            text = re.sub(esc + r"[\\/]+", "", text)  # paths under the root -> relative
            # the bare root only at a boundary, so siblings like <root>xyz stay intact
            text = re.sub(esc + r"(?=$|[^\w.-])", lambda _m: self.project.name, text)
        return text

    @property
    def language_name(self) -> str:
        return LANGUAGE_NAMES.get(self.lang, self.lang)


def _local(dt: datetime, tz: tzinfo | None) -> str:
    return dt.astimezone(tz).strftime("%Y-%m-%d %H:%M")


def _brief_in(ctx: _Ctx, b: SessionBrief, tz: tzinfo | None) -> _BriefIn:
    def reds(xs: list[str]) -> list[str]:
        return [ctx.red(x) for x in xs]

    research = reds(b.research)
    obj: dict[str, Any] = {
        "session_id": b.session_id,
        "start": _local(b.start, tz),
        "end": _local(b.end, tz),
        "ai_title": ctx.red(b.ai_title) if b.ai_title else None,
        "branch": ctx.red(b.branch) if b.branch else None,
        "prompts": reds(b.prompts),
        "files_changed": reds(b.files_changed),
        "commands": reds(b.commands),
        "research": research,
        "errors": reds(b.errors),
        "active_minutes": round(b.active_minutes, 1),
    }
    urls = frozenset(u.rstrip(".,;:") for r in research for u in _URL_RE.findall(r))
    return _BriefIn(b.start, b.end, b.session_id, obj, urls)


def _gather(ctx: _Ctx, period: Period) -> _Inputs:
    """Briefs + commits of the project in ``period``, projected and redacted."""
    briefs = repo.briefs_in(ctx.conn, period.start, period.end, [ctx.project.id])
    if not briefs:
        return _Inputs()
    tz = period.start.tzinfo
    # commits only by known author e-mails: without one, `git log` would return everyone's
    # commits (co-workers' work in the prompt) — spec §11a
    commits = (
        gitlog.commits_in(ctx.project.id, period, list(ctx.author_emails))
        if ctx.root and ctx.author_emails
        else []
    )
    return _Inputs(
        tuple(_brief_in(ctx, b, tz) for b in briefs),
        tuple(
            _CommitIn(
                c.ts,
                c.sha,
                {"sha": c.sha[:12], "date": _local(c.ts, tz), "subject": ctx.red(c.subject)},
            )
            for c in commits
        ),
    )


# --- cache ---------------------------------------------------------------------------------


def _key(ctx: _Ctx, start: datetime, end: datetime, input_hash: str, scope: str) -> str:
    payload = [
        ctx.project.id,
        scope,
        start.isoformat(),
        end.isoformat(),
        ctx.lang,
        input_hash,
        PROMPT_VERSION,
    ]
    return hashlib.sha256(json.dumps(payload).encode("utf-8")).hexdigest()


def _cache_get(ctx: _Ctx, key: str) -> ProjectDigest | None:
    text = repo.get_digest(ctx.conn, key)
    if text is None:
        return None
    try:
        return ProjectDigest.model_validate_json(text)
    except ValidationError:
        return None  # stale shape: rebuild


def _cache_put(
    ctx: _Ctx, key: str, start: datetime, end: datetime, input_hash: str, d: ProjectDigest
) -> None:
    repo.put_digest(ctx.conn, key, ctx.project.id, start, end, input_hash, d.model_dump_json())


# --- LLM steps -----------------------------------------------------------------------------


def _clean(ctx: _Ctx, d: ProjectDigest, valid_ids: set[str]) -> ProjectDigest:
    d = _redact_model(d, ctx.red).model_copy(update={"project": ctx.project.name})
    return validate_evidence(d, valid_ids)


def _digest_prompts(ctx: _Ctx, period: Period, inp: _Inputs) -> tuple[str, str]:
    common = {"language_name": ctx.language_name, "lang": ctx.lang}
    system = _render(
        "project_digest.j2",
        part="system",
        schema=_schema_text(PROJECT_DIGEST_JSON_SCHEMA),
        **common,
    )
    user = _render(
        "project_digest.j2",
        part="user",
        project_name=ctx.project.name,
        period_label=period.label(ctx.lang),
        briefs_json=inp.briefs_json(),
        commits_json=inp.commits_json(),
        **common,
    )
    return system, ctx.red(user)


def _merge_prompts(ctx: _Ctx, period: Period, parts: Sequence[ProjectDigest]) -> tuple[str, str]:
    common = {"language_name": ctx.language_name, "lang": ctx.lang}
    system = _render(
        "merge_digests.j2",
        part="system",
        schema=_schema_text(PROJECT_DIGEST_JSON_SCHEMA),
        **common,
    )
    user = _render(
        "merge_digests.j2",
        part="user",
        project_name=ctx.project.name,
        period_label=period.label(ctx.lang),
        digests_json=_data_json([p.model_dump() for p in parts]),
        **common,
    )
    return system, ctx.red(user)


def _call_digest(ctx: _Ctx, system: str, user: str, valid_ids: set[str]) -> ProjectDigest:
    d = _ask(ctx.provider, system, user, ProjectDigest, PROJECT_DIGEST_JSON_SCHEMA)
    return _clean(ctx, d, valid_ids)


def _split(ctx: _Ctx, period: Period, inp: _Inputs) -> list[_Inputs]:
    """Chronological groups whose estimated prompt fits the budget (oversized items alone)."""
    system, user = _digest_prompts(ctx, period, _Inputs())
    base = _tokens(system + user)
    stream: list[tuple[datetime, int, _BriefIn | _CommitIn]] = [
        (b.start, 0, b) for b in inp.briefs
    ] + [(c.ts, 1, c) for c in inp.commits]
    stream.sort(key=lambda t: (t[0], t[1]))
    groups: list[list[_BriefIn | _CommitIn]] = []
    cur: list[_BriefIn | _CommitIn] = []
    size = base
    for _, _, item in stream:
        cost = _tokens(_data_json(item.obj)) + 1
        if cur and size + cost > ctx.budget:
            groups.append(cur)
            cur, size = [], base
        cur.append(item)
        size += cost
    if cur:
        groups.append(cur)
    # a commits-only group joins its neighbour: digests are driven by session briefs
    merged: list[list[_BriefIn | _CommitIn]] = []
    pending: list[_BriefIn | _CommitIn] = []
    for g in groups:
        if not any(isinstance(x, _BriefIn) for x in g):
            if merged:
                merged[-1].extend(g)
            else:
                pending.extend(g)
            continue
        merged.append(pending + g)
        pending = []
    return [
        _Inputs(
            tuple(x for x in g if isinstance(x, _BriefIn)),
            tuple(x for x in g if isinstance(x, _CommitIn)),
        )
        for g in merged
    ]


def _merge_all(
    ctx: _Ctx, period: Period, parts: list[ProjectDigest], valid_ids: set[str]
) -> ProjectDigest:
    """Merge partial digests; hierarchically when one merge prompt would exceed the budget."""
    while len(parts) > 1:
        system, user = _merge_prompts(ctx, period, parts)
        if _tokens(system + user) <= ctx.budget:
            return _call_digest(ctx, system, user, valid_ids)
        base = _tokens("".join(_merge_prompts(ctx, period, [])))
        groups: list[list[ProjectDigest]] = []
        cur: list[ProjectDigest] = []
        size = base
        for p in parts:
            cost = _tokens(_data_json(p.model_dump())) + 1
            # at least two per group so every round shrinks the list
            if len(cur) >= 2 and size + cost > ctx.budget:
                groups.append(cur)
                cur, size = [], base
            cur.append(p)
            size += cost
        groups.append(cur)
        nxt: list[ProjectDigest] = []
        for g in groups:
            if len(g) == 1:
                nxt.append(g[0])
            else:
                s, u = _merge_prompts(ctx, period, g)
                nxt.append(_call_digest(ctx, s, u, valid_ids))
        parts = nxt
    return parts[0]


def _digest_inputs(ctx: _Ctx, period: Period, inp: _Inputs) -> ProjectDigest:
    """Digest from briefs: one call when within budget, else map (cached parts) + merge."""
    system, user = _digest_prompts(ctx, period, inp)
    if _tokens(system + user) <= ctx.budget:
        return _call_digest(ctx, system, user, inp.valid_ids)
    groups = _split(ctx, period, inp)
    if len(groups) <= 1:  # a single oversized brief cannot be split further
        return _call_digest(ctx, system, user, inp.valid_ids)
    parts: list[ProjectDigest] = []
    for g in groups:
        # stored under the group's own instants, never a period's midnight bounds
        start = min(b.start for b in g.briefs)
        end = max(b.end for b in g.briefs)
        key = _key(ctx, start, end, g.hash, "part")
        d = _cache_get(ctx, key)
        if d is None:
            s, u = _digest_prompts(ctx, period, g)
            d = _call_digest(ctx, s, u, g.valid_ids)
            _cache_put(ctx, key, start, end, g.hash, d)
        parts.append(d)
    return _merge_all(ctx, period, parts, inp.valid_ids)


# --- hierarchy (spec §6.1a) ----------------------------------------------------------------


def _midnight(d: date, tz: tzinfo | None) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=tz)


def _full_weeks(period: Period) -> list[Period]:
    """ISO weeks lying entirely inside ``period`` (local dates)."""
    tz = period.start.tzinfo
    first, last = period.start.date(), period.end.date()
    d = first + timedelta(days=(7 - first.weekday()) % 7)
    out: list[Period] = []
    while d + timedelta(days=7) <= last:
        out.append(Period(_midnight(d, tz), _midnight(d + timedelta(days=7), tz), "week"))
        d += timedelta(days=7)
    return out


def _months(period: Period) -> list[Period]:
    tz = period.start.tzinfo
    out: list[Period] = []
    d = date(period.start.year, period.start.month, 1)
    while _midnight(d, tz) < period.end:
        nxt = date(d.year + d.month // 12, d.month % 12 + 1, 1)
        out.append(Period(_midnight(d, tz), _midnight(nxt, tz), "month"))
        d = nxt
    return out


def _cached_child(ctx: _Ctx, child: Period) -> ProjectDigest | None:
    inp = _gather(ctx, child)
    if not inp.briefs:
        return None
    return _cache_get(ctx, _key(ctx, child.start, child.end, inp.hash, "period"))


def _hierarchical(ctx: _Ctx, period: Period, inp: _Inputs) -> ProjectDigest | None:
    """Month from cached weeks / year from cached months; None when no child is cached."""
    if period.kind == "month":
        children = _full_weeks(period)
    elif period.kind == "year":
        children = _months(period)
    else:
        return None
    cached = [(c, d) for c in children if (d := _cached_child(ctx, c)) is not None]
    if not cached:
        return None
    parts: list[ProjectDigest] = []
    cursor = period.start

    def fill(until: datetime) -> None:
        if until <= cursor:
            return
        if period.kind == "year":  # missing months: built (and cached) as months
            for m in _months(Period(cursor, until, "custom")):
                d = _digest_period(ctx, m, hierarchy=True)
                if d is not None:
                    parts.append(d)
        else:  # leftover days of the month: one custom range per gap
            d = _digest_period(ctx, Period(cursor, until, "custom"), hierarchy=False)
            if d is not None:
                parts.append(d)

    for child, d in cached:
        fill(child.start)
        parts.append(d)
        cursor = child.end
    fill(period.end)
    if len(parts) == 1:
        return parts[0]
    return _merge_all(ctx, period, parts, inp.valid_ids)


def _digest_period(ctx: _Ctx, period: Period, *, hierarchy: bool) -> ProjectDigest | None:
    inp = _gather(ctx, period)
    if not inp.briefs:
        return None
    key = _key(ctx, period.start, period.end, inp.hash, "period")
    hit = _cache_get(ctx, key)
    if hit is not None:
        return hit
    d = _hierarchical(ctx, period, inp) if hierarchy else None
    if d is None:
        d = _digest_inputs(ctx, period, inp)
    d = validate_evidence(d, inp.valid_ids)
    _cache_put(ctx, key, period.start, period.end, inp.hash, d)
    return d


# --- public API ----------------------------------------------------------------------------


def digest_items(d: ProjectDigest) -> list[repo.Item]:
    """Index items for a digest: one per feature/bugfix/technique/research/growth/..."""
    items: list[repo.Item] = []
    for f in d.features:
        body = f"{f.description} ({f.status})" if f.description else f"({f.status})"
        items.append(repo.Item("feature", f.name, body, list(f.evidence)))
    for b in d.bugfixes:
        items.append(repo.Item("bugfix", b.title, f"{b.cause} → {b.fix}", list(b.evidence)))
    for t in d.techniques:
        items.append(repo.Item("technique", t.name, f"{t.where} — {t.purpose}", []))
    for r in d.research:
        body = "\n".join(x for x in (r.summary, r.why, r.applied_to) if x)
        items.append(repo.Item("research", r.topic, body, list(r.evidence)))
    for s in d.growth:
        items.append(repo.Item("growth", s, "", []))
    for s in d.blockers:
        items.append(repo.Item("blocker", s, "", []))
    for s in d.next_steps:
        items.append(repo.Item("next_step", s, "", []))
    return [it for it in items if it.title.strip()]


def build_project_digest(
    conn: sqlite3.Connection,
    provider: LLMProvider,
    project: ProjectRef,
    period: Period,
    *,
    lang: Lang,
    budget_tokens: int,
    author_emails: Sequence[str],
    redact_opts: RedactOpts | None = None,
) -> ProjectDigest | None:
    """Digest of ``project`` over ``period`` (None, without any LLM call, if no briefs).

    The result is cached by its exact input and its items replace the index entries of
    ``(project, period)``. Raises ``LLMError`` when the LLM fails or keeps returning
    invalid JSON.
    """
    ctx = _Ctx(
        conn=conn,
        provider=provider,
        project=project,
        lang=lang,
        budget=budget_tokens,
        author_emails=tuple(author_emails),
        opts=redact_opts or RedactOpts(),
    )
    d = _digest_period(ctx, period, hierarchy=True)
    if d is None:
        return None
    repo.replace_items(conn, project.id, period.start, period.end, digest_items(d))
    return d


def build_period_summary(
    provider: LLMProvider,
    digests: Sequence[ProjectDigest],
    period: Period,
    lang: Lang,
    *,
    hours: Mapping[str, float] | None = None,
    redact_opts: RedactOpts | None = None,
) -> PeriodSummary:
    """Executive summary + next-period plan over all project digests of a report.

    ``hours`` maps project names (as in ``ProjectDigest.project``) to active hours.
    ``redact_opts`` (the user's ``cfg.redact``) applies to the prompt and the output.
    """
    opts = redact_opts or RedactOpts()

    def red(text: str) -> str:
        return redact_text(
            text, extra_patterns=opts.extra_patterns, redact_emails=opts.redact_emails
        )

    if not digests:
        return PeriodSummary(executive_summary="", next_period_plan=[])
    data: list[dict[str, Any]] = []
    for d in digests:
        entry: dict[str, Any] = {
            "project": d.project,
            "domain": d.domain,
            "scope": d.scope,
            "features": [
                {"name": f.name, "status": f.status, "description": f.description}
                for f in d.features
            ],
            "bugfixes": [b.title for b in d.bugfixes],
            "research": [r.topic for r in d.research],
            "growth": d.growth,
            "blockers": d.blockers,
            "next_steps": d.next_steps,
        }
        if hours is not None and d.project in hours:
            entry["hours"] = round(hours[d.project], 1)
        data.append(entry)
    common = {"language_name": LANGUAGE_NAMES.get(lang, lang), "lang": lang}
    system = _render(
        "period_summary.j2",
        part="system",
        schema=_schema_text(PERIOD_SUMMARY_JSON_SCHEMA),
        **common,
    )
    user = red(
        _render(
            "period_summary.j2",
            part="user",
            period_label=period.label(lang),
            digests_json=_data_json(data),
            has_hours=hours is not None,
            **common,
        )
    )
    s = _ask(provider, system, user, PeriodSummary, PERIOD_SUMMARY_JSON_SCHEMA)
    return _redact_model(s, red)
