"""Test doubles shared across test modules."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

Response = str | BaseException
Responder = Callable[[str, str], Response]

SID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


@dataclass(frozen=True)
class Call:
    system: str
    user: str
    json_schema: dict[str, Any] | None


class FakeProvider:
    """LLMProvider double: replies from a queue, then from ``responder``; records every call."""

    name = "fake"

    def __init__(self, responses: Iterable[Response] = (), responder: Responder | None = None):
        self._queue = list(responses)
        self._responder = responder
        self.calls: list[Call] = []

    def complete(self, system: str, user: str, *, json_schema: dict[str, Any] | None = None) -> str:
        self.calls.append(Call(system, user, json_schema))
        if self._queue:
            r = self._queue.pop(0)
        elif self._responder is not None:
            r = self._responder(system, user)
        else:
            raise AssertionError("FakeProvider: no response left")
        if isinstance(r, BaseException):
            raise r
        return r


def digest_json(**overrides: Any) -> str:
    """A valid ProjectDigest JSON document (fields overridable)."""
    d: dict[str, Any] = {
        "project": "whatever",
        "domain": "Web backend",
        "scope": "Shop API",
        "features": [],
        "bugfixes": [],
        "growth": [],
        "techniques": [],
        "research": [],
        "blockers": [],
        "next_steps": [],
    }
    d.update(overrides)
    return json.dumps(d, ensure_ascii=False)


def echo_responder(system: str, user: str) -> str:
    """One feature per session id seen in the prompt, citing that session as evidence."""
    sids = sorted(set(SID_RE.findall(user)))
    return digest_json(
        features=[
            {
                "name": f"feature {s[:8]}",
                "status": "done",
                "description": "done work",
                "sessions": [s],
                "evidence": [s],
            }
            for s in sids
        ]
    )
