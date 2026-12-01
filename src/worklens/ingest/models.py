"""Normalized transcript data types."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal


@dataclass(frozen=True, slots=True)
class ToolCall:
    name: str
    summary: str


@dataclass(frozen=True, slots=True)
class Event:
    uuid: str
    ts: datetime
    session_id: str
    cwd: str
    git_branch: str | None
    role: Literal["user", "assistant"]
    is_sidechain: bool
    text: str
    tool_calls: tuple[ToolCall, ...] = ()
    is_error: bool = False


@dataclass(frozen=True, slots=True)
class ParseResult:
    events: list[Event] = field(default_factory=list)
    ai_titles: dict[str, str] = field(default_factory=dict)
    bad_lines: int = 0
    end_offset: int = 0
