import sqlite3
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from worklens.digest.brief import SessionBrief
from worklens.projects import ProjectRef
from worklens.store import repo
from worklens.store.db import MIGRATIONS, connect
from worklens.store.search import search
from worklens.timeline import Segment


def D(day: int, h: int = 0, m: int = 0) -> datetime:
    return datetime(2026, 1, day, h, m, tzinfo=UTC)


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    c = connect(tmp_path / "t.db")
    yield c
    c.close()


def _items(conn, pid="p1", day=1, items=None):
    repo.replace_items(conn, pid, D(day), D(day + 7), items or [])


def test_migrations_idempotent(tmp_path: Path) -> None:
    p = tmp_path / "m.db"
    c = connect(p)
    assert c.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
    assert c.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    c.close()
    c = connect(p)
    assert c.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
    names = {r[0] for r in c.execute("SELECT name FROM sqlite_master")}
    assert {
        "projects",
        "cwd_map",
        "ingest_state",
        "sessions",
        "session_briefs",
        "activity_segments",
        "digests",
        "reports",
        "items",
        "items_fts",
    } <= names
    c.close()


def test_connect_default_uses_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("worklens.store.db.data_dir", lambda: tmp_path / "d" / "x")
    connect().close()
    assert (tmp_path / "d" / "x" / "worklens.db").exists()


def test_search_vietnamese_without_diacritics(conn) -> None:
    repo.upsert_project(conn, ProjectRef("p1", "Proj"))
    _items(
        conn,
        items=[
            repo.Item(
                "technique", "Tối ưu truy vấn bản đồ", "Giảm thời gian truy vấn PostGIS", ["a"]
            )
        ],
    )
    for q in ("toi uu", "ban do", "BẢN ĐỒ", "bản đồ", "tối ưu"):
        hits = search(conn, q)
        assert len(hits) == 1, q
        assert hits[0].title == "Tối ưu truy vấn bản đồ"
        assert hits[0].project == "Proj"


def test_search_filters_type_and_project(conn) -> None:
    repo.upsert_project(conn, ProjectRef("/a", "alpha"))
    repo.upsert_project(conn, ProjectRef("/b", "beta"))
    repo.replace_items(
        conn, "/a", D(1), D(8), [repo.Item("technique", "cache layer", "redis cache", [])]
    )
    repo.replace_items(
        conn, "/b", D(1), D(8), [repo.Item("bugfix", "cache bug", "stale cache", [])]
    )
    assert len(search(conn, "cache")) == 2
    assert [h.type for h in search(conn, "cache", type="bugfix")] == ["bugfix"]
    assert [h.project for h in search(conn, "cache", project="alpha")] == ["alpha"]
    assert [h.project for h in search(conn, "cache", project="/b")] == ["beta"]
    assert search(conn, "cache", start=D(9)) == []
    assert len(search(conn, "cache", start=D(7), end=D(20))) == 2
    assert search(conn, "cache", end=D(1)) == []
    assert len(search(conn, "cache", limit=1)) == 1
    assert search(conn, "   ") == []


def test_fts_query_special_chars(conn) -> None:
    repo.replace_items(
        conn, "p", D(1), D(8), [repo.Item("feature", "fix foo-bar", "uses a:b and c*", [])]
    )
    for q in [
        '"',
        "foo-bar",
        "a:b",
        "*",
        "NEAR(",
        '"unbalanced',
        "AND OR NOT",
        "'; DROP TABLE items;--",
    ]:
        search(conn, q)
    assert len(search(conn, "foo-bar")) == 1


def test_snippet_from_original_text(conn) -> None:
    body = "x " * 200 + "Tối ưu bản đồ here " + "y " * 200
    repo.replace_items(conn, "p", D(1), D(8), [repo.Item("feature", "t", body, [])])
    hit = search(conn, "ban do")[0]
    assert "bản đồ" in hit.snippet
    assert len(hit.snippet) < 200


def test_replace_items_syncs_fts(conn) -> None:
    _items(conn, items=[repo.Item("feature", "alpha thing", "b", [])])
    assert len(search(conn, "alpha")) == 1
    _items(conn, items=[repo.Item("feature", "beta thing", "b", [])])
    assert search(conn, "alpha") == []
    assert len(search(conn, "beta")) == 1
    assert conn.execute("SELECT COUNT(*) FROM items_fts").fetchone()[0] == 1


def test_report_unique_per_schedule_period(conn) -> None:
    kw = dict(
        schedule_name="weekly",
        kind="scheduled",
        period_start=D(1),
        period_end=D(8),
        projects=None,
        pdf_path=None,
        status="generated",
    )
    repo.record_report(conn, **kw)
    with pytest.raises(sqlite3.IntegrityError):
        repo.record_report(conn, **kw)
    # manual reports (no schedule) may repeat
    m = dict(kw, schedule_name=None, kind="manual")
    repo.record_report(conn, **m)
    repo.record_report(conn, **m)
    with pytest.raises(sqlite3.IntegrityError):
        repo.record_report(conn, **dict(kw, schedule_name="x", status="bogus"))


def test_report_status_flow(conn) -> None:
    rid = repo.record_report(
        conn,
        schedule_name="w",
        kind="scheduled",
        period_start=D(1),
        period_end=D(8),
        projects=["a"],
        pdf_path="/x.pdf",
        status="generated",
    )
    assert not repo.sent_report_exists(conn, "w", D(1), D(8))
    repo.update_report_status(conn, rid, "send_failed", error="boom")
    assert [r.id for r in repo.reports_with_status(conn, "w", "send_failed")] == [rid]
    repo.update_report_status(conn, rid, "sent", sent_at=D(9))
    row = repo.get_report_row(conn, "w", D(1), D(8))
    assert row and row.status == "sent" and row.sent_at == D(9) and row.error is None
    assert row.projects == ["a"] and row.pdf_path == "/x.pdf"
    assert repo.sent_report_exists(conn, "w", D(1), D(8))
    assert repo.get_report_row(conn, "w", D(2), D(8)) is None


def test_purge_before(conn) -> None:
    for day in (1, 20):
        sid = f"s{day}"
        repo.upsert_session(conn, repo.SessionRow(sid, "p", D(day), D(day, 1), 10, None, None))
        b = SessionBrief(sid, "p", D(day), D(day, 1), None, None, ["x"], [], [], [], [], 10)
        repo.add_brief(conn, b, D(day), D(day, 1))
        repo.add_segments(conn, sid, "p", [Segment(D(day), D(day, 1))])
        repo.put_digest(conn, f"k{day}", "p", D(day), D(day, 2), "h", "{}")
        repo.replace_items(conn, "p", D(day), D(day, 2), [repo.Item("feature", f"t{day}", "b", [])])
        repo.record_report(
            conn,
            schedule_name=None,
            kind="manual",
            period_start=D(day),
            period_end=D(day, 2),
            projects=None,
            pdf_path=None,
            status="generated",
        )
    n = repo.purge_before(conn, D(10))
    assert n == 6
    assert [s.id for s in repo.sessions_in(conn, D(1), D(30), None)] == ["s20"]
    assert len(repo.briefs_in(conn, D(1), D(30), None)) == 1
    assert len(repo.segments_in(conn, D(1), D(30), None)) == 1
    assert repo.get_digest(conn, "k1") is None and repo.get_digest(conn, "k20") == "{}"
    assert conn.execute("SELECT COUNT(*) FROM items_fts").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0] == 1
    assert repo.earliest_ingested(conn) == D(20)
    assert repo.purge_before(conn, D(10)) == 0


def test_segments_not_duplicated_on_reinsert(conn) -> None:
    segs = [Segment(D(1, 9), D(1, 10)), Segment(D(1, 11), D(1, 12))]
    repo.add_segments(conn, "s", "p", segs)
    repo.add_segments(conn, "s", "p", segs)
    got = repo.segments_in(conn, D(1), D(2), "p")
    assert got == segs
    assert repo.segments_in(conn, D(1), D(2), "other") == []
    assert repo.segments_by_session_in(conn, D(1), D(2), None) == {"s": segs}
    # overlap, unclipped
    assert repo.segments_in(conn, D(1, 9, 30), D(1, 9, 40), None) == [segs[0]]
    assert repo.segments_in(conn, D(1, 10), D(1, 11), None) == []


def test_brief_roundtrip_json(conn) -> None:
    b = SessionBrief(
        "s",
        "p",
        D(1, 9),
        D(1, 10),
        "Titel đồ",
        "main",
        ["p1"],
        ["f.py"],
        ["ls"],
        ["q"],
        ["e"],
        12.5,
    )
    assert SessionBrief.from_json(b.to_json()) == b
    repo.add_brief(conn, b, D(1, 9), D(1, 10))
    b2 = SessionBrief("s", "p", D(1, 9), D(1, 10), "new", None, [], [], [], [], [], 1)
    repo.add_brief(conn, b2, D(1, 9), D(1, 10))  # upsert same chunk
    got = repo.briefs_in(conn, D(1), D(2), ["p"])
    assert got == [b2]
    assert repo.briefs_in(conn, D(1), D(2), ["zzz"]) == []
    assert repo.briefs_in(conn, D(1), D(2), []) == []
    b3 = SessionBrief("s", "p", D(1, 11), D(1, 12), None, None, [], [], [], [], [], 1)
    repo.add_brief(conn, b3, D(1, 11), D(1, 12))
    assert [x.start for x in repo.briefs_in(conn, D(1), D(2), None)] == [D(1, 9), D(1, 11)]
    assert [x.start for x in repo.briefs_in(conn, D(1, 10, 30), D(2), None)] == [D(1, 11)]


def test_datetime_stored_utc_text(conn) -> None:
    tz = timezone(timedelta(hours=7))
    start = datetime(2026, 1, 1, 8, 0, tzinfo=tz)  # 01:00 UTC
    repo.upsert_session(
        conn, repo.SessionRow("s", "p", start, start + timedelta(hours=1), 1, None, None)
    )
    raw = conn.execute('SELECT start, "end" FROM sessions').fetchone()
    assert raw[0] == "2026-01-01T01:00:00.000000+00:00"
    assert raw[1] == "2026-01-01T02:00:00.000000+00:00"
    got = repo.sessions_in(conn, D(1), D(2), None)[0]
    assert got.start == start and got.start.utcoffset() == timedelta(0)
    with pytest.raises(ValueError):
        repo.upsert_session(
            conn, repo.SessionRow("n", "p", datetime(2026, 1, 1), D(1), 0, None, None)
        )


def test_session_upsert_merges(conn) -> None:
    repo.upsert_session(conn, repo.SessionRow("s", "p", D(1, 5), D(1, 6), 10, "T", "main"))
    repo.upsert_session(conn, repo.SessionRow("s", "p", D(1, 4), D(1, 5), 20, None, None))
    repo.upsert_session(conn, repo.SessionRow("s", "p", D(1, 5), D(1, 8), 30, None, "dev"))
    r = repo.sessions_in(conn, D(1), D(2), ["p"])[0]
    assert (r.start, r.end, r.active_minutes, r.ai_title, r.branch) == (
        D(1, 4),
        D(1, 8),
        30,
        "T",
        "dev",
    )
    assert repo.sessions_in(conn, D(2), D(3), None) == []


def test_simple_tables(conn) -> None:
    repo.upsert_project(conn, ProjectRef("p", "one"))
    repo.upsert_project(conn, ProjectRef("p", "two"))
    assert repo.list_projects(conn) == [ProjectRef("p", "two")]
    assert repo.get_cwd_map(conn, "/c") is None
    repo.set_cwd_map(conn, "/c", "p")
    repo.set_cwd_map(conn, "/c", "q")
    assert repo.get_cwd_map(conn, "/c") == "q"
    assert repo.get_ingest_state(conn, "f") is None
    repo.set_ingest_state(conn, repo.IngestState("f", 10, 1.5, 5))
    repo.set_ingest_state(conn, repo.IngestState("f", 20, 2.5, 15))
    assert repo.get_ingest_state(conn, "f") == repo.IngestState("f", 20, 2.5, 15)


def test_digests(conn) -> None:
    assert repo.get_digest(conn, "k") is None
    repo.put_digest(conn, "k1", "p", D(1), D(8), "h1", '{"a":1}')
    repo.put_digest(conn, "k2", "p", D(1), D(8), "h2", '{"a":2}')
    assert repo.get_digest(conn, "k1") == '{"a":1}'
    assert repo.latest_digest_for(conn, "p", D(1), D(8)) == '{"a":2}'
    repo.put_digest(conn, "k1", "p", D(1), D(8), "h3", '{"a":3}')
    assert repo.latest_digest_for(conn, "p", D(1), D(8)) == '{"a":3}'
    assert repo.latest_digest_for(conn, "p", D(2), D(8)) is None


def test_earliest_ingested_empty(conn) -> None:
    assert repo.earliest_ingested(conn) is None


# --- v2: meta + ingest helpers ---------------------------------------------------


def test_meta_roundtrip(conn: sqlite3.Connection) -> None:
    assert repo.get_meta(conn, "last_ingest") is None
    repo.set_meta(conn, "last_ingest", '{"files": 1}')
    repo.set_meta(conn, "last_ingest", '{"files": 2}')
    assert repo.get_meta(conn, "last_ingest") == '{"files": 2}'


def test_v1_db_upgrades_to_v2(tmp_path: Path) -> None:
    from worklens.store.db import _split

    p = tmp_path / "old.db"
    raw = sqlite3.connect(p)
    for stmt in _split(MIGRATIONS[0]):
        raw.execute(stmt)
    raw.execute("PRAGMA user_version = 1")
    raw.commit()
    raw.close()
    c = connect(p)
    assert c.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS) >= 2
    repo.set_meta(c, "k", "v")
    assert repo.get_meta(c, "k") == "v"
    c.close()


def _brief(sid: str = "s1", start: datetime | None = None) -> SessionBrief:
    st = start or D(1, 8)
    return SessionBrief(
        sid, "p1", st, st + timedelta(minutes=5), "t", "main", ["hi"], [], [], [], [], 7.0
    )


def test_get_brief_and_latest_chunk_end(conn: sqlite3.Connection) -> None:
    assert repo.get_brief(conn, "s1", D(1, 8)) is None
    assert repo.latest_chunk_end(conn, "s1") is None
    b1 = _brief()
    repo.add_brief(conn, b1, D(1, 8), D(1, 9))
    repo.add_brief(conn, _brief(start=D(2, 8)), D(2, 8), D(2, 10))
    assert repo.get_brief(conn, "s1", D(1, 8)) == b1
    assert repo.latest_chunk_end(conn, "s1") == D(2, 10)


def test_get_session_and_segments_for_session(conn: sqlite3.Connection) -> None:
    assert repo.get_session(conn, "s1") is None
    row = repo.SessionRow("s1", "p1", D(1, 8), D(1, 9), 3.0, "title", "main")
    repo.upsert_session(conn, row)
    assert repo.get_session(conn, "s1") == row
    repo.update_session_title(conn, "s1", "new")
    got = repo.get_session(conn, "s1")
    assert got is not None and got.ai_title == "new"
    repo.add_segments(conn, "s1", "p1", [Segment(D(2, 8), D(2, 9)), Segment(D(1, 8), D(1, 9))])
    repo.add_segments(conn, "s2", "p1", [Segment(D(1, 8), D(1, 9))])
    assert repo.segments_for_session(conn, "s1") == [
        Segment(D(1, 8), D(1, 9)),
        Segment(D(2, 8), D(2, 9)),
    ]


def test_zero_length_chunk_at_period_start_included(conn: sqlite3.Connection) -> None:
    b = SessionBrief("s1", "p1", D(2), D(2), None, None, ["x"], [], [], [], [], 2.0)
    repo.add_brief(conn, b, D(2), D(2))
    repo.upsert_session(conn, repo.SessionRow("s1", "p1", D(2), D(2), 2.0, None, None))
    assert repo.briefs_in(conn, D(2), D(3), None) == [b]
    assert [s.id for s in repo.sessions_in(conn, D(2), D(3), None)] == ["s1"]
    assert repo.briefs_in(conn, D(1), D(2), None) == []  # end is exclusive
    assert repo.sessions_in(conn, D(1), D(2), None) == []


def test_purge_keeps_scheduled_report_rows(conn) -> None:
    kw = dict(kind="scheduled", projects=None, pdf_path=None, status="sent")
    repo.record_report(conn, schedule_name="w", period_start=D(1), period_end=D(8), **kw)
    repo.purge_before(conn, D(20))
    row = repo.get_report_row(conn, "w", D(1), D(8))
    assert row is not None and row.status == "sent"


def test_report_row_by_local_dates(conn) -> None:
    rid = repo.record_report(
        conn, schedule_name="w", kind="scheduled", period_start=D(1), period_end=D(8),
        projects=None, pdf_path=None, status="sent", local_dates=("2026-01-01", "2026-01-08"),
    )  # fmt: skip
    row = repo.get_report_row_by_local_dates(conn, "w", "2026-01-01", "2026-01-08")
    assert row is not None and row.id == rid and row.local_start == "2026-01-01"
    assert repo.get_report_row_by_local_dates(conn, "w", "2026-01-02", "2026-01-08") is None


def test_v2_db_with_reports_upgrades(tmp_path: Path) -> None:
    from worklens.store.db import _split

    p = tmp_path / "old2.db"
    raw = sqlite3.connect(p)
    for script in MIGRATIONS[:2]:
        for stmt in _split(script):
            raw.execute(stmt)
    raw.execute(
        "INSERT INTO reports(schedule_name, kind, period_start, period_end, status, created_at) "
        "VALUES ('w','scheduled','a','b','sent','c')"
    )
    raw.execute("PRAGMA user_version = 2")
    raw.commit()
    raw.close()
    c = connect(p)
    r = c.execute("SELECT local_start, local_end FROM reports").fetchone()
    assert tuple(r) == (None, None)
    c.close()
