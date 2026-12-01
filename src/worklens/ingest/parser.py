"""Fault-tolerant parser for Claude Code transcript JSONL files."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from worklens.ingest.models import Event, ParseResult, ToolCall

MAX_SUMMARY = 300

_SUMMARY_KEYS: dict[str, tuple[str, ...]] = {
    "Edit": ("file_path",),
    "Write": ("file_path",),
    "MultiEdit": ("file_path",),
    "Read": ("file_path",),
    "NotebookEdit": ("notebook_path", "file_path"),
    "Bash": ("command",),
    "WebSearch": ("query",),
    "WebFetch": ("url",),
    "Grep": ("pattern",),
    "Glob": ("pattern",),
    "Agent": ("description",),
    "Task": ("description",),
}


def _summarize(name: str, tool_input: object) -> str:
    keys = _SUMMARY_KEYS.get(name)
    if not keys or not isinstance(tool_input, dict):
        return ""
    for key in keys:
        value = tool_input.get(key)
        if isinstance(value, str):
            return value[:MAX_SUMMARY]
    return ""


def _parse_ts(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        ts = datetime.fromisoformat(value)
    except ValueError:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return ts.astimezone(UTC)


def _flatten(content: object) -> tuple[str, tuple[ToolCall, ...], bool]:
    if isinstance(content, str):
        return content, (), False
    if not isinstance(content, list):
        return "", (), False
    texts: list[str] = []
    calls: list[ToolCall] = []
    is_error = False
    for block in content:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            text = block.get("text")
            if isinstance(text, str):
                texts.append(text)
        elif kind == "tool_use":
            name = block.get("name")
            if isinstance(name, str):
                calls.append(ToolCall(name, _summarize(name, block.get("input"))))
        elif kind == "tool_result" and block.get("is_error") is True:
            is_error = True
    return "\n".join(texts), tuple(calls), is_error


def _to_event(rec: dict[str, Any], in_subdir: bool) -> Event | None:
    role = rec.get("type")
    if role not in ("user", "assistant"):
        return None
    message = rec.get("message")
    if not isinstance(message, dict):
        return None
    if rec.get("isMeta") is True or rec.get("isCompactSummary") is True:
        return None
    ts = _parse_ts(rec.get("timestamp"))
    session_id = rec.get("sessionId")
    if ts is None or not isinstance(session_id, str) or not session_id:
        return None
    text, calls, is_error = _flatten(message.get("content"))
    cwd = rec.get("cwd")
    branch = rec.get("gitBranch")
    uuid = rec.get("uuid")
    role_lit: Literal["user", "assistant"] = "user" if role == "user" else "assistant"
    return Event(
        uuid=uuid if isinstance(uuid, str) else "",
        ts=ts,
        session_id=session_id,
        cwd=cwd if isinstance(cwd, str) else "",
        git_branch=branch if isinstance(branch, str) and branch else None,
        role=role_lit,
        is_sidechain=rec.get("isSidechain") is True or in_subdir,
        text=text,
        tool_calls=calls,
        is_error=is_error,
    )


def _in_session_subdir(path: Path) -> bool:
    """True when the file sits below ``<slug>/<sessionId>/`` (subagent transcripts)."""
    return any(part == "subagents" for part in path.parts) or (
        path.parent.parent != path.parent and _looks_like_session_dir(path.parent)
    )


def _looks_like_session_dir(directory: Path) -> bool:
    # Top-level transcripts live in <slug>/; a session subdir is <slug>/<sessionId>/
    # and holds a sibling "<sessionId>.jsonl" next to it OR is named like a UUID.
    name = directory.name
    if (directory.parent / f"{name}.jsonl").exists():
        return True
    return len(name) == 36 and name.count("-") == 4


def parse_file(path: Path, start_offset: int = 0) -> ParseResult:
    """Parse ``path`` from ``start_offset``; never raises on malformed content."""
    in_subdir = _in_session_subdir(path)
    events: list[Event] = []
    titles: dict[str, str] = {}
    bad = 0
    offset = start_offset
    with path.open("rb") as fh:
        fh.seek(start_offset)
        for raw in fh:
            if not raw.endswith(b"\n"):
                break  # partial trailing line: leave for next run
            offset += len(raw)
            line = raw.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except (ValueError, RecursionError):
                bad += 1
                continue
            if not isinstance(rec, dict):
                bad += 1
                continue
            rtype = rec.get("type")
            if rtype in ("ai-title", "aiTitle"):
                title, sid = rec.get("aiTitle"), rec.get("sessionId")
                if isinstance(title, str) and isinstance(sid, str) and title:
                    titles[sid] = title
                continue
            event = _to_event(rec, in_subdir)
            if event is not None:
                events.append(event)
    return ParseResult(events=events, ai_titles=titles, bad_lines=bad, end_offset=offset)
