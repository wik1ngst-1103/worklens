"""Deterministic offline LLM for tests ONLY (enabled by ``WORKLENS_FAKE_LLM=1``).

It never touches the network. Digest prompts get one feature per session id found in the
prompt (cited as evidence, so evidence checks keep it); summary prompts get a fixed
executive summary. Do not set ``WORKLENS_FAKE_LLM`` outside of tests: reports would carry
canned text instead of a real summary.
"""

from __future__ import annotations

import json
import re
from typing import Any

_SID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


class FakeLLM:
    name = "fake"

    def complete(self, system: str, user: str, *, json_schema: dict[str, Any] | None = None) -> str:
        if "executive_summary" in system:
            return json.dumps(
                {"executive_summary": "Fake summary of the period.", "next_period_plan": []}
            )
        sids = sorted(set(_SID_RE.findall(user)))
        features = [
            {
                "name": f"feature {s[:8]}",
                "status": "done",
                "description": "work done",
                "sessions": [s],
                "evidence": [s],
            }
            for s in sids
        ]
        return json.dumps(
            {"project": "", "domain": "Software", "scope": "Fake scope", "features": features}
        )
