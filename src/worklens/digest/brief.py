"""Redacted per-session brief: the unit of long-term storage."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime


def _iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        raise ValueError("naive datetime is not allowed")
    return dt.astimezone(UTC).isoformat()


@dataclass(frozen=True)
class SessionBrief:
    session_id: str
    project_id: str
    start: datetime
    end: datetime
    ai_title: str | None
    branch: str | None
    prompts: list[str]
    files_changed: list[str]
    commands: list[str]
    research: list[str]
    errors: list[str]
    active_minutes: float

    def to_json(self) -> str:
        return json.dumps(
            {
                "session_id": self.session_id,
                "project_id": self.project_id,
                "start": _iso(self.start),
                "end": _iso(self.end),
                "ai_title": self.ai_title,
                "branch": self.branch,
                "prompts": self.prompts,
                "files_changed": self.files_changed,
                "commands": self.commands,
                "research": self.research,
                "errors": self.errors,
                "active_minutes": self.active_minutes,
            },
            ensure_ascii=False,
        )

    @classmethod
    def from_json(cls, s: str) -> SessionBrief:
        d = json.loads(s)
        return cls(
            session_id=d["session_id"],
            project_id=d["project_id"],
            start=datetime.fromisoformat(d["start"]).astimezone(UTC),
            end=datetime.fromisoformat(d["end"]).astimezone(UTC),
            ai_title=d.get("ai_title"),
            branch=d.get("branch"),
            prompts=list(d.get("prompts", [])),
            files_changed=list(d.get("files_changed", [])),
            commands=list(d.get("commands", [])),
            research=list(d.get("research", [])),
            errors=list(d.get("errors", [])),
            active_minutes=float(d.get("active_minutes", 0.0)),
        )
