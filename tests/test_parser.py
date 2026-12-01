import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from worklens.ingest.locate import iter_transcript_files
from worklens.ingest.models import ToolCall
from worklens.ingest.parser import parse_file

ROOT = Path(__file__).parent / "fixtures" / "claude" / "projects"
S1 = "11111111-1111-4111-8111-111111111111"
MAIN = ROOT / "-home-dev-shop-api" / f"{S1}.jsonl"
SUB = ROOT / "-home-dev-shop-api" / S1 / "subagents" / "agent-a1.jsonl"
MESSY = ROOT / "-home-dev-notes" / "22222222-2222-4222-8222-222222222222.jsonl"
WIN = ROOT / "-C--Users-dev-proj-app" / "33333333-3333-4333-8333-333333333333.jsonl"


def _write(path: Path, *records: object, raw: str = "") -> Path:
    lines = [r if isinstance(r, str) else json.dumps(r) for r in records]
    path.write_text("\n".join(lines) + "\n" + raw, encoding="utf-8")
    return path


def _rec(role: str, content: object, **extra: object) -> dict[str, object]:
    base: dict[str, object] = {
        "type": role,
        "uuid": "x",
        "sessionId": "s",
        "timestamp": "2026-11-10T08:00:00.000Z",
        "cwd": "/w",
        "message": {"role": role, "content": content},
    }
    base.update(extra)
    return base


def test_parses_user_and_assistant_text() -> None:
    r = parse_file(MAIN)
    texts = [(e.role, e.text) for e in r.events]
    assert ("user", "Add a cart endpoint") in texts
    assert ("assistant", "I will add the endpoint.") in texts
    first = r.events[0]
    assert first.ts == datetime(2026, 11, 10, 8, 0, tzinfo=UTC)
    assert first.cwd == "/home/dev/shop-api"
    assert first.git_branch == "feat/cart"
    assert first.session_id == S1
    assert first.is_sidechain is False


def test_drops_thinking_and_image_blocks() -> None:
    r = parse_file(MAIN)
    assert all("secret reasoning" not in e.text for e in r.events)
    assert r.events[0].text == "Add a cart endpoint"


def test_tool_use_summaries(tmp_path: Path) -> None:
    r = parse_file(MAIN)
    calls = [c for e in r.events for c in e.tool_calls]
    assert ToolCall("Edit", "/home/dev/shop-api/cart.py") in calls
    assert ToolCall("Bash", "pytest -q") in calls
    assert ToolCall("WebSearch", "fastapi cart best practices") in calls
    assert ToolCall("WebFetch", "https://example.com/docs") in calls
    assert ToolCall("Grep", "def cart") in calls
    assert ToolCall("TodoWrite", "") in calls
    assert all("OLD" not in c.summary and "NEW" not in c.summary for c in calls)
    long = _write(
        tmp_path / "l.jsonl",
        _rec("assistant", [{"type": "tool_use", "name": "Bash", "input": {"command": "x" * 1000}}]),
    )
    (call,) = parse_file(long).events[0].tool_calls
    assert len(call.summary) == 300


def test_tool_result_error_flag() -> None:
    r = parse_file(MAIN)
    res = next(e for e in r.events if e.uuid == "u2")
    assert res.role == "user"
    assert res.text == ""
    assert res.is_error is True
    assert not any(e.is_error for e in r.events if e.uuid != "u2")


def test_bad_lines_counted_not_raised() -> None:
    r = parse_file(MESSY)
    assert r.bad_lines == 2
    assert [e.uuid for e in r.events] == ["n1", "n3"]


def test_string_content_supported() -> None:
    r = parse_file(MESSY)
    assert [e.text for e in r.events] == ["plain string prompt", "string reply"]


def test_sidechain_flag_from_subdir(tmp_path: Path) -> None:
    r = parse_file(SUB)
    assert r.events and all(e.is_sidechain for e in r.events)
    assert all(e.session_id == S1 for e in r.events)
    slug = tmp_path / "-slug"
    (slug / "sess").mkdir(parents=True)
    _write(slug / "sess.jsonl", _rec("user", "parent"))
    f = _write(slug / "sess" / "a.jsonl", _rec("user", "hi", isSidechain=False))
    assert parse_file(f).events[0].is_sidechain is True
    top = _write(slug / "top.jsonl", _rec("user", "hi", isSidechain=True))
    assert parse_file(top).events[0].is_sidechain is True
    top2 = _write(slug / "top2.jsonl", _rec("user", "hi"))
    assert parse_file(top2).events[0].is_sidechain is False


def test_ai_title_collected() -> None:
    assert parse_file(MAIN).ai_titles == {S1: "Add cart endpoint"}
    assert parse_file(MESSY).ai_titles == {"22222222-2222-4222-8222-222222222222": "Notes cleanup"}


def test_windows_cwd_preserved() -> None:
    r = parse_file(WIN)
    assert r.events[0].cwd == "C:\\Users\\dev\\proj\\app"
    assert r.events[1].tool_calls == (ToolCall("Read", "C:\\Users\\dev\\proj\\app\\login.py"),)


def test_offset_resume(tmp_path: Path) -> None:
    f = _write(tmp_path / "a.jsonl", _rec("user", "one"))
    first = parse_file(f)
    assert len(first.events) == 1
    assert first.end_offset == f.stat().st_size
    assert parse_file(f, first.end_offset).events == []
    with f.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_rec("user", "two")) + "\n")
    again = parse_file(f, first.end_offset)
    assert [e.text for e in again.events] == ["two"]


def test_partial_trailing_line_not_consumed(tmp_path: Path) -> None:
    f = _write(tmp_path / "a.jsonl", _rec("user", "one"), raw='{"type":"user","uu')
    r = parse_file(f)
    assert r.bad_lines == 0
    assert len(r.events) == 1
    complete = len((json.dumps(_rec("user", "one")) + "\n").encode())
    assert r.end_offset == complete


def test_meta_and_compact_summary_skipped(tmp_path: Path) -> None:
    f = _write(
        tmp_path / "a.jsonl",
        _rec("user", "meta", isMeta=True),
        _rec("user", "summary", isCompactSummary=True),
        _rec("user", "real"),
    )
    assert [e.text for e in parse_file(f).events] == ["real"]


def test_iter_transcript_files_recurses_and_missing_dir(tmp_path: Path) -> None:
    files = {p.name for p in iter_transcript_files(ROOT)}
    assert files == {f"{S1}.jsonl", "agent-a1.jsonl"} | {
        MESSY.name,
        WIN.name,
    }
    assert list(iter_transcript_files(tmp_path / "nope")) == []


def test_modified_after_filters_files(tmp_path: Path) -> None:
    (tmp_path / "s").mkdir()
    old = _write(tmp_path / "s" / "old.jsonl", _rec("user", "o"))
    new = _write(tmp_path / "s" / "new.jsonl", _rec("user", "n"))
    now = datetime.now(UTC)
    os.utime(old, ((now - timedelta(days=10)).timestamp(),) * 2)
    cutoff = now - timedelta(days=1)
    assert [p.name for p in iter_transcript_files(tmp_path, cutoff)] == ["new.jsonl"]
    assert sorted(p.name for p in iter_transcript_files(tmp_path)) == ["new.jsonl", "old.jsonl"]
    assert new.exists()
