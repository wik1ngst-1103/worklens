"""Build redacted session briefs from parsed transcript events (spec 6.6, tier 1; no LLM)."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from datetime import datetime, timedelta

from worklens.digest.brief import SessionBrief
from worklens.ingest.models import Event
from worklens.projects import ProjectRef
from worklens.redact import redact_text
from worklens.timeline import Segment, merge_segments, segments_from_timestamps, total_minutes

MAX_PROMPT_CHARS = 500
MAX_PROMPTS = 30
MAX_COMMANDS = 60
MAX_FILES = 200
MAX_RESEARCH = 40
MAX_ERRORS = 20
MAX_TITLE_CHARS = 200
_MIN_PROMPT_CHARS = 20

_FILE_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
_SYSTEM_REMINDER = re.compile(r"<system-reminder>.*?(?:</system-reminder>|\Z)", re.DOTALL)
_META_PREFIXES = (
    "<command-name>",
    "<command-message>",
    "<command-args>",
    "<local-command-stdout>",
    "<local-command-stderr>",
    "Caveat:",
)
# Concept-question keywords (vi/en). Multi-word / stem keywords match as prefixes,
# short ones ("vs", "why") only as whole words.
_CONCEPT = re.compile(
    r"(?<!\w)(?:là gì|khác nhau|khác gì|so sánh|tại sao|vì sao|nên dùng|cách hoạt động"
    r"|what is|what are|differen|compar|versus|how does|should i use|best practice"
    r"|(?:vs|why)(?!\w))",
    re.IGNORECASE,
)


def estimate_tokens(text: str) -> int:
    """Rough token estimate: one token per four characters."""
    return len(text) // 4


def _clean_prompt(text: str) -> str | None:
    """Human-typed prompt text, or None for Claude Code meta messages."""
    stripped = text.lstrip()
    if stripped.startswith(_META_PREFIXES):
        return None
    cleaned = _SYSTEM_REMINDER.sub("", text).strip()
    return cleaned or None


def _dedupe(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _keep_ends(items: list[str], limit: int) -> list[str]:
    """At most ``limit`` items: the first half and the last half, dropping the middle."""
    if limit <= 0:
        return []
    if len(items) <= limit:
        return list(items)
    head = (limit + 1) // 2
    tail = limit - head
    return items[:head] + (items[-tail:] if tail else [])


def _is_concept_question(prompt: str) -> bool:
    return "?" in prompt and _CONCEPT.search(prompt) is not None


def build_brief(
    events: list[Event],
    *,
    project: ProjectRef,
    ai_title: str | None,
    token_budget: int = 6000,
    extra_patterns: Sequence[str] = (),
    redact_emails: bool = False,
    idle_gap_min: int = 15,
    tail_min: int = 2,
    prev_event_ts: datetime | None = None,
) -> SessionBrief:
    """Summarize one session's events into a redacted :class:`SessionBrief`.

    Every string is passed through :func:`redact_text` before it enters the brief.
    ``prev_event_ts`` is the session's last already-stored event (from an earlier ingest
    chunk); when it is within ``idle_gap_min`` of the first event, the gap counts as
    active time (minus the previous chunk's tail, which that chunk already counted).
    """
    if not events:
        raise ValueError("build_brief needs at least one event")
    root = None if project.id.startswith("alias:") else project.id or None

    def red(text: str) -> str:
        return redact_text(
            text, project_root=root, extra_patterns=extra_patterns, redact_emails=redact_emails
        )

    ordered = sorted(events, key=lambda e: e.ts)
    prompts: list[str] = []
    files: list[str] = []
    commands: list[str] = []
    research: list[str] = []
    errors: list[str] = []
    branch: str | None = None
    last_call: tuple[str, str] | None = None

    for e in ordered:
        if e.git_branch:
            branch = e.git_branch
        if e.role == "user" and not e.is_sidechain:
            cleaned = _clean_prompt(e.text)
            if cleaned is not None:
                prompt = red(cleaned)[:MAX_PROMPT_CHARS]
                prompts.append(prompt)
                if _is_concept_question(prompt):
                    research.append(prompt)
        if e.is_error and last_call is not None:
            name, summary = last_call
            errors.append(f"{name}: {red(summary)}" if summary else name)
        for call in e.tool_calls:
            last_call = (call.name, call.summary)
            if not call.summary:
                continue
            if call.name in _FILE_TOOLS:
                files.append(red(call.summary))
            elif call.name == "Bash":
                commands.append(red(call.summary))
            elif call.name in ("WebSearch", "WebFetch"):
                research.append(red(call.summary))

    segs = segments_from_timestamps([e.ts for e in ordered], idle_gap_min, tail_min)
    bridge = bridge_segment(prev_event_ts, ordered[0].ts, idle_gap_min)
    if bridge is not None:
        start = min(bridge.start + timedelta(minutes=tail_min), bridge.end)
        if start < bridge.end:
            segs.append(Segment(start, bridge.end))
    brief = SessionBrief(
        session_id=ordered[0].session_id,
        project_id=project.id,
        start=ordered[0].ts,
        end=ordered[-1].ts,
        ai_title=red(ai_title)[:MAX_TITLE_CHARS] if ai_title else None,
        branch=red(branch) if branch else None,
        prompts=_keep_ends(prompts, MAX_PROMPTS),
        files_changed=_keep_ends(_dedupe(files), MAX_FILES),
        commands=_keep_ends(_dedupe(commands), MAX_COMMANDS),
        research=_keep_ends(_dedupe(research), MAX_RESEARCH),
        errors=_dedupe(errors)[:MAX_ERRORS],
        active_minutes=total_minutes(merge_segments(segs)),
    )
    return fit_budget(brief, token_budget)


def bridge_segment(
    prev_ts: datetime | None, first_ts: datetime, idle_gap_min: int
) -> Segment | None:
    """``[prev_ts, first_ts)`` when an ingest boundary split a gap shorter than the idle gap."""
    if prev_ts is None or not prev_ts < first_ts:
        return None
    if first_ts - prev_ts > timedelta(minutes=idle_gap_min):
        return None
    return Segment(prev_ts, first_ts)


def merge_briefs(
    old: SessionBrief, new: SessionBrief, *, active_minutes: float, token_budget: int = 6000
) -> SessionBrief:
    """Union two briefs of the same session chunk (e.g. main + subagent transcript)."""
    merged = SessionBrief(
        session_id=old.session_id,
        project_id=new.project_id,
        start=min(old.start, new.start),
        end=max(old.end, new.end),
        ai_title=new.ai_title or old.ai_title,
        branch=new.branch or old.branch,
        prompts=_keep_ends(old.prompts + new.prompts, MAX_PROMPTS),
        files_changed=_keep_ends(_dedupe(old.files_changed + new.files_changed), MAX_FILES),
        commands=_keep_ends(_dedupe(old.commands + new.commands), MAX_COMMANDS),
        research=_keep_ends(_dedupe(old.research + new.research), MAX_RESEARCH),
        errors=_dedupe(old.errors + new.errors)[:MAX_ERRORS],
        active_minutes=active_minutes,
    )
    return fit_budget(merged, token_budget)


def _over(brief: SessionBrief, budget: int) -> bool:
    return estimate_tokens(brief.to_json()) > budget


_ListField = tuple[
    Callable[[SessionBrief], list[str]], Callable[[SessionBrief, list[str]], SessionBrief]
]
_COMMANDS: _ListField = (lambda b: b.commands, lambda b, v: replace(b, commands=v))
_RESEARCH: _ListField = (lambda b: b.research, lambda b, v: replace(b, research=v))
_FILES: _ListField = (lambda b: b.files_changed, lambda b, v: replace(b, files_changed=v))
_PROMPTS: _ListField = (lambda b: b.prompts, lambda b, v: replace(b, prompts=v))
_ERRORS: _ListField = (lambda b: b.errors, lambda b, v: replace(b, errors=v))


def _shrink(brief: SessionBrief, budget: int, field: _ListField, floor: int) -> SessionBrief:
    """Drop middle items of ``field`` until the brief fits or ``floor`` items remain."""
    get, put = field
    while _over(brief, budget):
        items = get(brief)
        if len(items) <= floor:
            break
        brief = put(brief, _keep_ends(items, len(items) - 1))
    return brief


def fit_budget(brief: SessionBrief, budget: int) -> SessionBrief:
    """Trim a brief until ``estimate_tokens(brief.to_json()) <= budget``.

    Order: commands, research, files_changed, prompts (drop middle, keep 2), shorter
    prompts, errors, remaining prompts, then title/branch. A budget smaller than the
    fixed fields alone cannot be met; the smallest possible brief is returned.
    """
    if not _over(brief, budget):
        return brief
    brief = _shrink(brief, budget, _COMMANDS, 0)
    brief = _shrink(brief, budget, _RESEARCH, 0)
    brief = _shrink(brief, budget, _FILES, 0)
    brief = _shrink(brief, budget, _PROMPTS, 2)
    limit = MAX_PROMPT_CHARS
    while _over(brief, budget) and limit > _MIN_PROMPT_CHARS:
        limit = max(_MIN_PROMPT_CHARS, limit * 3 // 4)
        brief = replace(brief, prompts=[p[:limit] for p in brief.prompts])
    brief = _shrink(brief, budget, _ERRORS, 0)
    brief = _shrink(brief, budget, _PROMPTS, 0)
    if _over(brief, budget):
        brief = replace(brief, ai_title=(brief.ai_title or "")[:40] or None, branch=None)
    return brief
