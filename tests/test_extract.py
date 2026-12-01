from datetime import UTC, datetime, timedelta

import pytest

from worklens.digest.extract import build_brief, estimate_tokens, merge_briefs
from worklens.ingest.models import Event, ToolCall
from worklens.projects import ProjectRef

PROJ = ProjectRef("/home/alice/shop", "shop")
T0 = datetime(2026, 11, 10, 8, 0, tzinfo=UTC)
FAKE_KEY = "sk-ant-api03-" + "Ab3xQ9zL" * 5


def ev(
    i: int,
    role: str = "user",
    text: str = "",
    calls: tuple[ToolCall, ...] = (),
    *,
    sidechain: bool = False,
    is_error: bool = False,
    branch: str | None = "main",
) -> Event:
    return Event(
        uuid=f"e{i}",
        ts=T0 + timedelta(seconds=30 * i),
        session_id="s1",
        cwd="/home/alice/shop",
        git_branch=branch,
        role="user" if role == "user" else "assistant",
        is_sidechain=sidechain,
        text=text,
        tool_calls=calls,
        is_error=is_error,
    )


def test_estimate_tokens() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("a" * 400) == 100


def test_brief_truncates_prompts() -> None:
    b = build_brief([ev(0, text="x" * 2000)], project=PROJ, ai_title=None)
    assert b.prompts == ["x" * 500]


def test_brief_caps_prompt_count() -> None:
    events = [ev(i, text=f"prompt {i}") for i in range(50)]
    b = build_brief(events, project=PROJ, ai_title=None)
    assert len(b.prompts) == 30
    assert b.prompts[:15] == [f"prompt {i}" for i in range(15)]
    assert b.prompts[15:] == [f"prompt {i}" for i in range(35, 50)]


def test_brief_redacts_secrets_in_commands() -> None:
    cmd = f'curl -H "Authorization: Bearer {FAKE_KEY}" https://api.example.com'
    b = build_brief(
        [ev(0, "assistant", calls=(ToolCall("Bash", cmd),))], project=PROJ, ai_title=None
    )
    assert len(b.commands) == 1
    assert "sk-ant" not in b.to_json()
    assert "curl" in b.commands[0]


def test_brief_redacts_every_field() -> None:
    events = [
        ev(0, text=f"use key {FAKE_KEY} please", branch=f"leak-{FAKE_KEY}"),
        ev(1, "assistant", calls=(ToolCall("Edit", "/home/alice/shop/src/app.py"),)),
        ev(2, "assistant", calls=(ToolCall("WebFetch", "https://x.io/a?token=abc123def"),)),
        ev(3, "user", is_error=True),
    ]
    b = build_brief(events, project=PROJ, ai_title=f"title {FAKE_KEY}")
    out = b.to_json()
    assert "sk-ant" not in out
    assert "abc123def" not in out
    assert b.files_changed == ["src/app.py"]
    assert b.errors == ["WebFetch: https://x.io/a?token=[REDACTED]"]


def test_brief_extra_patterns_and_emails() -> None:
    b = build_brief(
        [ev(0, text="ticket ACME-1234 from bob@corp.example")],
        project=PROJ,
        ai_title=None,
        extra_patterns=[r"ACME-\d+"],
        redact_emails=True,
    )
    assert "ACME-1234" not in b.prompts[0]
    assert "bob@corp.example" not in b.prompts[0]


def test_alias_project_root_not_used_for_paths() -> None:
    b = build_brief(
        [ev(0, "assistant", calls=(ToolCall("Write", "/home/alice/x/y.py"),))],
        project=ProjectRef("alias:shop", "shop"),
        ai_title=None,
    )
    assert b.files_changed == ["~/x/y.py"]


def test_brief_research_from_websearch() -> None:
    events = [
        ev(0, "assistant", calls=(ToolCall("WebSearch", "fastapi cart best practices"),)),
        ev(1, "assistant", calls=(ToolCall("WebFetch", "https://example.com/docs"),)),
        ev(2, text="Redis và Memcached khác nhau thế nào?"),
        ev(3, text="What is CRDT?"),
        ev(4, text="fix the bug please"),  # no question
        ev(5, text="can you run the tests?"),  # question without concept keyword
        ev(6, text="open the vscode settings?"),  # "vs" only as a whole word
        ev(7, text="how do I run the tests?"),  # ordinary task question
        ev(8, text="How does the event loop work?"),
    ]
    b = build_brief(events, project=PROJ, ai_title=None)
    assert b.research == [
        "fastapi cart best practices",
        "https://example.com/docs",
        "Redis và Memcached khác nhau thế nào?",
        "What is CRDT?",
        "How does the event loop work?",
    ]


def test_brief_within_token_budget() -> None:
    events = [ev(i, text=f"{i} " + "word " * 120) for i in range(40)]
    events += [
        ev(100 + i, "assistant", calls=(ToolCall("Bash", f"make target{i} " + "y" * 250),))
        for i in range(80)
    ]
    events += [
        ev(300 + i, "assistant", calls=(ToolCall("Edit", f"src/mod{i}/" + "f" * 200),))
        for i in range(80)
    ]
    for budget in (6000, 2000, 500):
        b = build_brief(events, project=PROJ, ai_title="t", token_budget=budget)
        assert estimate_tokens(b.to_json()) <= budget
    big = build_brief(events, project=PROJ, ai_title="t", token_budget=6000)
    assert big.prompts and big.prompts[0].startswith("0 ")  # prompts kept longest


def test_meta_prompts_skipped() -> None:
    events = [
        ev(0, text="<system-reminder>internal stuff</system-reminder>"),
        ev(1, text="<command-name>/clear</command-name>"),
        ev(2, text="<command-message>x</command-message>"),
        ev(3, text="<local-command-stdout>out</local-command-stdout>"),
        ev(4, text="<local-command-stderr>err</local-command-stderr>"),
        ev(5, text="Caveat: The messages below were generated by the user"),
        ev(6, text="real prompt<system-reminder>hidden</system-reminder> tail"),
        ev(7, text="   "),
        ev(8, "assistant", text="assistant text is not a prompt"),
        ev(9, text="subagent instructions", sidechain=True),
    ]
    b = build_brief(events, project=PROJ, ai_title=None)
    assert b.prompts == ["real prompt tail"]


def test_sidechain_contributes_tools_not_prompts() -> None:
    events = [
        ev(0, text="main prompt"),
        ev(1, "assistant", calls=(ToolCall("Edit", "a.py"),), sidechain=True),
        ev(2, "assistant", calls=(ToolCall("Bash", "ls"),), sidechain=True),
        ev(3, "user", is_error=True, sidechain=True),
    ]
    b = build_brief(events, project=PROJ, ai_title=None)
    assert b.prompts == ["main prompt"]
    assert b.files_changed == ["a.py"]
    assert b.commands == ["ls"]
    assert b.errors == ["Bash: ls"]


def test_files_commands_dedupe_and_kinds() -> None:
    calls = (
        ToolCall("Edit", "a.py"),
        ToolCall("Write", "b.py"),
        ToolCall("MultiEdit", "a.py"),
        ToolCall("NotebookEdit", "n.ipynb"),
        ToolCall("Read", "r.py"),
        ToolCall("Bash", "pytest"),
        ToolCall("Bash", "pytest"),
        ToolCall("Edit", ""),
    )
    b = build_brief([ev(0, "assistant", calls=calls)], project=PROJ, ai_title=None)
    assert b.files_changed == ["a.py", "b.py", "n.ipynb"]
    assert b.commands == ["pytest"]


def test_times_branch_title_and_active_minutes() -> None:
    events = [ev(0, text="a", branch=None), ev(1, branch="feat/x"), ev(60, branch=None)]
    b = build_brief(events, project=PROJ, ai_title="Title")
    assert b.session_id == "s1" and b.project_id == PROJ.id
    assert b.start == T0 and b.end == T0 + timedelta(minutes=30)
    assert b.branch == "feat/x"
    assert b.ai_title == "Title"
    # [0, 30s] + 2 tail, then gap of 29.5 min > 15 → single event + 2 tail
    assert b.active_minutes == pytest.approx(2.5 + 2.0)
    b2 = build_brief(events, project=PROJ, ai_title=None, idle_gap_min=60, tail_min=0)
    assert b2.active_minutes == pytest.approx(30.0)


def test_build_brief_rejects_empty() -> None:
    with pytest.raises(ValueError):
        build_brief([], project=PROJ, ai_title=None)


def test_merge_briefs_unions_lists() -> None:
    a = build_brief(
        [ev(0, text="p1"), ev(1, "assistant", calls=(ToolCall("Edit", "a.py"),))],
        project=PROJ,
        ai_title=None,
    )
    b = build_brief(
        [ev(2, text="p2"), ev(3, "assistant", calls=(ToolCall("Edit", "a.py"),))],
        project=PROJ,
        ai_title="T",
    )
    m = merge_briefs(a, b, active_minutes=9.0)
    assert m.prompts == ["p1", "p2"]
    assert m.files_changed == ["a.py"]
    assert m.start == a.start and m.end == b.end
    assert m.ai_title == "T" and m.active_minutes == 9.0
