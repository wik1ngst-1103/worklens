import json
import shutil
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from worklens.config import Config, ProjectsConfig
from worklens.digest.brief import SessionBrief
from worklens.ingest import incremental
from worklens.ingest.incremental import IngestStats, ingest_incremental
from worklens.store import repo
from worklens.store.db import connect

FIXTURES = Path(__file__).parent / "fixtures" / "claude" / "projects"
S1 = "11111111-1111-4111-8111-111111111111"
S2 = "22222222-2222-4222-8222-222222222222"
FAKE_KEY = "sk-ant-api03-" + "Ab3xQ9zL" * 5
FAKE_GH = "ghp_" + "Zq8Wk2Lm" * 5
ALL = (datetime(2000, 1, 1, tzinfo=UTC), datetime(2100, 1, 1, tzinfo=UTC))


def no_git(args: list[str], cwd: str) -> str | None:
    return None


@pytest.fixture
def claude(tmp_path: Path) -> Path:
    base = tmp_path / "claude"
    shutil.copytree(FIXTURES, base / "projects")
    return base


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = connect(tmp_path / "data" / "w.db")
    yield c
    c.close()


def cfg_for(claude: Path, **projects: object) -> Config:
    return Config(claude_dir=str(claude), projects=ProjectsConfig.model_validate(projects))


def run(conn: sqlite3.Connection, cfg: Config) -> IngestStats:
    return ingest_incremental(conn, cfg, git_runner=no_git)


def main_file(claude: Path) -> Path:
    return claude / "projects" / "-home-dev-shop-api" / f"{S1}.jsonl"


def notes_file(claude: Path) -> Path:
    return claude / "projects" / "-home-dev-notes" / f"{S2}.jsonl"


def rec(uuid: str, ts: str, *, sid: str = S1, cwd: str = "/home/dev/shop-api", **kw: object) -> str:
    role = kw.pop("role", "user")
    content = kw.pop("content", f"prompt {uuid}")
    d: dict[str, object] = {
        "type": role,
        "uuid": uuid,
        "sessionId": sid,
        "timestamp": ts,
        "cwd": cwd,
        "gitBranch": "feat/cart",
        "message": {"role": role, "content": content},
    }
    d.update(kw)
    return json.dumps(d)


def append(path: Path, *lines: str) -> None:
    with path.open("a", encoding="utf-8") as fh:
        for line in lines:
            fh.write(line + "\n")


def count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def test_ingest_fixtures(claude: Path, conn: sqlite3.Connection) -> None:
    calls: list[tuple[int, int]] = []
    stats = ingest_incremental(
        conn, cfg_for(claude), git_runner=no_git, progress=lambda d, t: calls.append((d, t))
    )
    assert stats == IngestStats(files=4, new_events=10, bad_lines=2)
    assert calls == [(1, 4), (2, 4), (3, 4), (4, 4)]
    assert {p.name for p in repo.list_projects(conn)} == {"shop-api", "notes", "app"}
    assert count(conn, "sessions") == 3
    s2 = repo.get_session(conn, S2)
    assert s2 is not None and s2.ai_title == "Notes cleanup" and s2.project_id == "/home/dev/notes"
    meta = json.loads(repo.get_meta(conn, "last_ingest") or "{}")
    assert meta["files"] == 4 and meta["new_events"] == 10 and meta["bad_lines"] == 2
    assert "at" in meta


def test_ingest_twice_no_duplicates(claude: Path, conn: sqlite3.Connection) -> None:
    run(conn, cfg_for(claude))
    before = [count(conn, t) for t in ("sessions", "session_briefs", "activity_segments")]
    stats = run(conn, cfg_for(claude))
    assert stats == IngestStats(files=0, new_events=0, bad_lines=0)
    after = [count(conn, t) for t in ("sessions", "session_briefs", "activity_segments")]
    assert before == after


def test_ingest_appended_lines_only(claude: Path, conn: sqlite3.Connection) -> None:
    run(conn, cfg_for(claude))
    n_briefs = count(conn, "session_briefs")
    append(
        main_file(claude),
        rec("u9", "2026-11-10T09:00:00.000Z", content="Now add checkout"),
        rec("a9", "2026-11-10T09:00:30.000Z", role="assistant", content="Done."),
    )
    stats = run(conn, cfg_for(claude))
    assert stats.files == 1 and stats.new_events == 2
    assert count(conn, "session_briefs") == n_briefs + 1
    new = repo.get_brief(conn, S1, datetime(2026, 11, 10, 9, tzinfo=UTC))
    assert new is not None and new.prompts == ["Now add checkout"]
    assert new.ai_title == "Add cart endpoint"  # carried over from the stored session
    s1 = repo.get_session(conn, S1)
    assert s1 is not None and s1.end == datetime(2026, 11, 10, 9, 0, 30, tzinfo=UTC)


def test_partial_line_completed_later(claude: Path, conn: sqlite3.Connection) -> None:
    run(conn, cfg_for(claude))
    line = rec("u9", "2026-11-10T09:00:00.000Z")
    with main_file(claude).open("a", encoding="utf-8") as fh:
        fh.write(line[:20])
    assert run(conn, cfg_for(claude)).new_events == 0
    with main_file(claude).open("a", encoding="utf-8") as fh:
        fh.write(line[20:] + "\n")
    assert run(conn, cfg_for(claude)).new_events == 1


def test_ingest_truncated_file_rescans(claude: Path, conn: sqlite3.Connection) -> None:
    run(conn, cfg_for(claude))
    path = notes_file(claude)
    first = path.read_text(encoding="utf-8").splitlines()[0]  # already-ingested n1
    newer = rec("n9", "2026-11-12T09:00:00.000Z", sid=S2, cwd="/home/dev/notes")
    path.write_text(first + "\n" + newer + "\n", encoding="utf-8")  # smaller than before
    stats = run(conn, cfg_for(claude))
    assert stats.files == 1 and stats.new_events == 1
    briefs = [b for b in repo.briefs_in(conn, *ALL, None) if b.session_id == S2]
    assert [b.prompts for b in briefs] == [["plain string prompt"], ["prompt n9"]]
    st = repo.get_ingest_state(conn, str(path))
    assert st is not None and st.offset == path.stat().st_size


def test_denied_project_skipped(claude: Path, conn: sqlite3.Connection) -> None:
    stats = run(conn, cfg_for(claude, deny_projects=["shop-*", "/home/dev/notes"]))
    assert stats.files == 4 and stats.new_events == 2  # only the Windows project
    assert [p.name for p in repo.list_projects(conn)] == ["app"]
    assert {r[0] for r in conn.execute("SELECT session_id FROM session_briefs")} == {
        "33333333-3333-4333-8333-333333333333"
    }
    assert count(conn, "activity_segments") == count(conn, "sessions") == 1


def test_segments_stored_and_queryable(claude: Path, conn: sqlite3.Connection) -> None:
    run(conn, cfg_for(claude))
    day = (datetime(2026, 11, 10, tzinfo=UTC), datetime(2026, 11, 11, tzinfo=UTC))
    by_session = repo.segments_by_session_in(conn, *day, "/home/dev/shop-api")
    assert set(by_session) == {S1}
    assert repo.segments_in(conn, *day, "/home/dev/notes") == []
    # main 08:00:00-08:00:40 (+2 tail) and subagent 08:01:00-08:01:30 (+2) merge to 3.5 min
    s1 = repo.get_session(conn, S1)
    assert s1 is not None and s1.active_minutes == pytest.approx(3.5)
    assert [s.project_id for s in repo.sessions_in(conn, *day, ["/home/dev/shop-api"])] == [
        "/home/dev/shop-api"
    ]


def test_ingest_subagent_file_counts_toward_parent_session(
    claude: Path, conn: sqlite3.Connection
) -> None:
    run(conn, cfg_for(claude))
    rows = conn.execute("SELECT * FROM sessions WHERE id = ?", (S1,)).fetchall()
    assert len(rows) == 1
    s1 = repo.get_session(conn, S1)
    assert s1 is not None
    assert s1.start == datetime(2026, 11, 10, 8, 0, tzinfo=UTC)
    assert s1.end == datetime(2026, 11, 10, 8, 1, 30, tzinfo=UTC)  # from the subagent file
    briefs = [b for b in repo.briefs_in(conn, *ALL, None) if b.session_id == S1]
    assert all(b.project_id == "/home/dev/shop-api" for b in briefs)
    assert not any("Explore the repo layout" in p for b in briefs for p in b.prompts)


def test_chunk_collision_merges(claude: Path, conn: sqlite3.Connection) -> None:
    sub_dir = claude / "projects" / "-home-dev-shop-api" / S1 / "subagents"
    append(
        sub_dir / "agent-b2.jsonl",
        rec(
            "sb1",
            "2026-11-10T08:00:00.000Z",  # same instant as the main file's first event
            isSidechain=True,
            role="assistant",
            content=[
                {
                    "type": "tool_use",
                    "name": "Write",
                    "input": {"file_path": "/home/dev/shop-api/b.py"},
                }
            ],
        ),
    )
    run(conn, cfg_for(claude))
    merged = repo.get_brief(conn, S1, datetime(2026, 11, 10, 8, tzinfo=UTC))
    assert merged is not None
    assert set(merged.files_changed) == {"cart.py", "b.py"}
    assert merged.prompts == ["Add a cart endpoint"]
    assert merged.commands == ["pytest -q"]
    assert merged.end == datetime(2026, 11, 10, 8, 0, 40, tzinfo=UTC)
    assert merged.active_minutes == pytest.approx(40 / 60 + 2)


def test_vanished_file_skipped(
    claude: Path, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = list(incremental.iter_transcript_files(claude / "projects"))
    ghost = claude / "projects" / "-gone" / "x.jsonl"
    monkeypatch.setattr(incremental, "iter_transcript_files", lambda d: [ghost, *real])
    orig = incremental.parse_file

    def flaky(path: Path, start_offset: int = 0):  # type: ignore[no-untyped-def]
        if path == notes_file(claude):
            raise PermissionError("denied")
        return orig(path, start_offset)

    monkeypatch.setattr(incremental, "parse_file", flaky)
    stats = run(conn, cfg_for(claude))
    assert stats.files == 3 and stats.new_events == 8
    assert repo.get_ingest_state(conn, str(ghost)) is None
    assert repo.get_ingest_state(conn, str(notes_file(claude))) is None


def test_crash_mid_file_does_not_advance_offset(
    claude: Path, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*a: object, **k: object) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setattr(incremental.repo, "add_segments", boom)
    with pytest.raises(RuntimeError):
        run(conn, cfg_for(claude))
    assert count(conn, "ingest_state") == count(conn, "session_briefs") == 0
    monkeypatch.undo()
    assert run(conn, cfg_for(claude)).new_events == 10


def test_title_only_append_updates_session(claude: Path, conn: sqlite3.Connection) -> None:
    run(conn, cfg_for(claude))
    append(
        main_file(claude), json.dumps({"type": "ai-title", "aiTitle": "Renamed", "sessionId": S1})
    )
    run(conn, cfg_for(claude))
    s1 = repo.get_session(conn, S1)
    assert s1 is not None and s1.ai_title == "Renamed"


def test_empty_cwd_events_skipped(claude: Path, conn: sqlite3.Connection) -> None:
    path = claude / "projects" / "-x" / "s9.jsonl"
    path.parent.mkdir()
    append(path, rec("z1", "2026-11-10T10:00:00.000Z", sid="s9", cwd=""))
    stats = run(conn, cfg_for(claude))
    assert stats.new_events == 10
    assert repo.get_session(conn, "s9") is None
    assert repo.get_ingest_state(conn, str(path)) is not None


def test_secrets_in_tool_input_and_url_redacted_in_stored_brief(
    claude: Path, conn: sqlite3.Connection
) -> None:
    path = claude / "projects" / "-home-alice-proj" / "s7.jsonl"
    path.parent.mkdir()
    kw = {"sid": "s7", "cwd": "/home/alice/proj"}
    tools = [
        {
            "type": "tool_use",
            "name": "Bash",
            "input": {"command": f"git push https://x:{FAKE_GH}@github.com/a/b"},
        },
        {
            "type": "tool_use",
            "name": "Bash",
            "input": {"command": f"export GITHUB_TOKEN={FAKE_GH}"},
        },
        {
            "type": "tool_use",
            "name": "WebFetch",
            "input": {"url": "https://api.example.com/v1?token=s3cr3tValue99"},
        },
        {
            "type": "tool_use",
            "name": "Edit",
            "input": {"file_path": "/home/alice/private/diary.txt"},
        },
    ]
    append(
        path,
        rec(
            "p1", "2026-11-10T10:00:00.000Z", content=f"my key is {FAKE_KEY}, what is OAuth?", **kw
        ),
        rec("p2", "2026-11-10T10:00:10.000Z", role="assistant", content=tools, **kw),
        json.dumps({"type": "ai-title", "aiTitle": f"Rotate {FAKE_KEY}", "sessionId": "s7"}),
    )
    run(conn, cfg_for(claude))
    raw = " ".join(r[0] for r in conn.execute("SELECT json FROM session_briefs"))
    raw += " ".join(str(tuple(r)) for r in conn.execute("SELECT * FROM sessions"))
    for leaked in ("sk-ant", FAKE_KEY, FAKE_GH, "ghp_", "s3cr3tValue99", "/home/alice/private"):
        assert leaked not in raw
    brief = next(
        SessionBrief.from_json(r[0])
        for r in conn.execute("SELECT json FROM session_briefs WHERE session_id = 's7'")
    )
    assert brief.files_changed == ["~/private/diary.txt"]
    assert brief.research[-1] == "https://api.example.com/v1?token=[REDACTED]"


def _active_after(claude: Path, conn: sqlite3.Connection, split: bool) -> float:
    path = claude / "projects" / "-home-dev-gap" / "s5.jsonl"
    path.parent.mkdir()
    kw = {"sid": "s5", "cwd": "/home/dev/gap"}
    append(path, rec("g1", "2026-11-10T08:00:00.000Z", **kw))
    if split:
        run(conn, cfg_for(claude))
    append(path, rec("g2", "2026-11-10T08:10:00.000Z", **kw))
    run(conn, cfg_for(claude))
    s5 = repo.get_session(conn, "s5")
    assert s5 is not None
    brief_total = sum(b.active_minutes for b in repo.briefs_in(conn, *ALL, ["/home/dev/gap"]))
    assert brief_total == pytest.approx(s5.active_minutes)  # chunk briefs don't double count
    return s5.active_minutes


@pytest.mark.parametrize("split", [False, True])
def test_active_time_independent_of_ingest_boundary(
    claude: Path, conn: sqlite3.Connection, split: bool
) -> None:
    # 08:00 and 08:10 with idle 15, tail 2 -> one segment 08:00-08:12 either way
    assert _active_after(claude, conn, split) == pytest.approx(12.0)


def test_gap_longer_than_idle_not_bridged(claude: Path, conn: sqlite3.Connection) -> None:
    path = claude / "projects" / "-home-dev-gap" / "s6.jsonl"
    path.parent.mkdir()
    kw = {"sid": "s6", "cwd": "/home/dev/gap"}
    append(path, rec("h1", "2026-11-10T08:00:00.000Z", **kw))
    run(conn, cfg_for(claude))
    append(path, rec("h2", "2026-11-10T09:00:00.000Z", **kw))
    run(conn, cfg_for(claude))
    s6 = repo.get_session(conn, "s6")
    assert s6 is not None and s6.active_minutes == pytest.approx(4.0)
