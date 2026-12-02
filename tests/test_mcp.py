from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from worklens import mcp_server
from worklens.config import Config
from worklens.digest.schema import Feature, ProjectDigest
from worklens.projects import ProjectRef
from worklens.store import repo
from worklens.store.db import connect
from worklens.timeline import Segment

TZ = ZoneInfo("Asia/Ho_Chi_Minh")
ROOT = "/srv/secret-root"
A = ProjectRef(f"{ROOT}/acme-portal", "acme-portal")
B = ProjectRef(f"{ROOT}/data-pipeline", "data-pipeline")
S1, S2, S3 = "s-1", "s-2", "s-3"
START = datetime(2026, 11, 2, tzinfo=TZ)
END = datetime(2026, 11, 9, tzinfo=TZ)


def make_config() -> Config:
    cfg = Config()
    cfg.time.timezone = "Asia/Ho_Chi_Minh"  # match TZ used to seed data
    return cfg


def L(day: int, h: int = 9) -> datetime:
    return datetime(2026, 11, day, h, tzinfo=TZ)


def add_session(
    conn: sqlite3.Connection, sid: str, p: ProjectRef, start: datetime, mins: int
) -> None:
    end = start + timedelta(minutes=mins)
    repo.upsert_session(conn, repo.SessionRow(sid, p.id, start, end, mins, "t", "main"))
    repo.add_segments(conn, sid, p.id, [Segment(start, end)])


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / "w.db"
    c = connect(path)
    for p in (A, B):
        repo.upsert_project(c, p)
    add_session(c, S1, A, L(3), 60)
    add_session(c, S2, A, L(4), 30)
    add_session(c, S3, B, L(5), 90)
    repo.replace_items(
        c,
        A.id,
        START,
        END,
        [repo.Item("technique", "Redis cache", "Dùng Redis để cache giỏ hàng", [])],
    )
    repo.replace_items(
        c, B.id, START, END, [repo.Item("research", "Kafka", "so sánh redis streams", [])]
    )
    d = ProjectDigest(
        project="acme-portal",
        features=[
            Feature(name="Login", status="done", sessions=[S1]),
            Feature(name="Cart", status="done", sessions=[S1, S2]),
        ],
    )
    repo.put_digest(c, "k1", A.id, START, END, "h", d.model_dump_json())
    c.close()
    yield path
    # nothing


def factory(path: Path) -> Any:
    return lambda: mcp_server.open_readonly(path)


def test_search_work_returns_hits(db: Path) -> None:
    hits = mcp_server.search_work(make_config(), factory(db), "redis")
    assert {h["project"] for h in hits} == {"acme-portal", "data-pipeline"}
    assert set(hits[0]) == {"project", "type", "title", "snippet", "from", "to"}
    only = mcp_server.search_work(
        make_config(), factory(db), "redis", project="acme-portal", type="technique"
    )
    assert [h["title"] for h in only] == ["Redis cache"]
    assert mcp_server.search_work(make_config(), factory(db), "redis", from_date="2026-12-01") == []
    assert len(mcp_server.search_work(make_config(), factory(db), "redis", limit=1)) == 1


def test_get_report_never_calls_llm(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: Any, **k: Any) -> None:
        raise AssertionError("LLM must not be called")

    monkeypatch.setattr("worklens.digest.pipeline.build_project_digest", boom)
    monkeypatch.setattr("worklens.llm.get_provider", boom, raising=False)
    r = mcp_server.get_report(make_config(), factory(db), "2026-11-02", "2026-11-08")
    assert r["available"] is True
    assert [p["project"] for p in r["projects"]] == ["acme-portal"]
    assert r["projects"][0]["digest"]["features"][0]["name"] == "Login"
    one = mcp_server.get_report(
        make_config(), factory(db), "2026-11-02", "2026-11-08", project=A.id
    )
    assert one["available"] is True
    miss = mcp_server.get_report(make_config(), factory(db), "2026-10-01", "2026-10-07")
    assert miss["available"] is False
    assert "worklens report --from 2026-10-01 --to 2026-10-07" in miss["hint"]


def test_time_summary_by_project(db: Path) -> None:
    rows = mcp_server.time_summary(make_config(), factory(db), "2026-11-02", "2026-11-08")
    assert rows == [
        {"project": "acme-portal", "hours": 1.5, "sessions": 2},
        {"project": "data-pipeline", "hours": 1.5, "sessions": 1},
    ]


def test_time_summary_by_feature(db: Path) -> None:
    rows = mcp_server.time_summary(
        make_config(), factory(db), "2026-11-02", "2026-11-08", "feature"
    )
    by = {(r["project"], r["feature"]): r["hours"] for r in rows}
    # S1 (60 min) is in two features -> 30 min each; S2 (30 min) only in Cart
    assert by[("acme-portal", "Login")] == 0.5
    assert by[("acme-portal", "Cart")] == 1.0
    assert ("data-pipeline", "(chưa có digest)") in by


def test_list_projects(db: Path) -> None:
    rows = mcp_server.list_projects(make_config(), factory(db), "2026-11-02", "2026-11-08")
    assert {r["name"] for r in rows} == {"acme-portal", "data-pipeline"}
    assert all(set(r) == {"name", "sessions", "hours"} for r in rows)


def test_tools_never_write_db(db: Path) -> None:
    before = (db.stat().st_mtime_ns, db.stat().st_size)
    cfg, f = make_config(), factory(db)
    mcp_server.search_work(cfg, f, "redis")
    mcp_server.list_projects(cfg, f, None, None)
    mcp_server.get_report(cfg, f, "2026-11-02", "2026-11-08")
    mcp_server.time_summary(cfg, f, "2026-11-02", "2026-11-08", "feature")
    assert (db.stat().st_mtime_ns, db.stat().st_size) == before
    conn = mcp_server.open_readonly(db)
    assert conn is not None
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("DELETE FROM items")
    conn.close()


def test_no_db_returns_hint(tmp_path: Path) -> None:
    f = factory(tmp_path / "missing.db")
    cfg = make_config()
    r = mcp_server.get_report(cfg, f, "2026-11-02", "2026-11-08")
    assert r["available"] is False and "worklens init" in r["hint"]
    for res in (
        mcp_server.search_work(cfg, f, "x"),
        mcp_server.list_projects(cfg, f, None, None),
        mcp_server.time_summary(cfg, f, "2026-11-02", "2026-11-08"),
    ):
        assert res == [{"available": False, "hint": mcp_server.NO_DB_HINT}]
    assert not (tmp_path / "missing.db").exists()


def test_deny_projects_excluded(db: Path) -> None:
    cfg = make_config()
    cfg.projects.deny_projects = ["data-*"]
    f = factory(db)
    assert {h["project"] for h in mcp_server.search_work(cfg, f, "redis")} == {"acme-portal"}
    assert [r["name"] for r in mcp_server.list_projects(cfg, f, None, None)] == ["acme-portal"]
    assert [r["project"] for r in mcp_server.time_summary(cfg, f, "2026-11-02", "2026-11-08")] == [
        "acme-portal"
    ]
    assert (
        mcp_server.get_report(cfg, f, "2026-11-02", "2026-11-08", project="data-pipeline")[
            "available"
        ]
        is False
    )


def test_no_paths_in_results(db: Path) -> None:
    cfg, f = make_config(), factory(db)
    out = [
        mcp_server.search_work(cfg, f, "redis"),
        mcp_server.list_projects(cfg, f, None, None),
        mcp_server.get_report(cfg, f, "2026-11-02", "2026-11-08"),
        mcp_server.time_summary(cfg, f, "2026-11-02", "2026-11-08"),
        mcp_server.time_summary(cfg, f, "2026-11-02", "2026-11-08", "feature"),
    ]
    assert ROOT not in json.dumps(out, ensure_ascii=False)


def test_invalid_date_raises(db: Path) -> None:
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        mcp_server.get_report(make_config(), factory(db), "11/02/2026", "2026-11-08")
    with pytest.raises(ValueError):
        mcp_server.time_summary(make_config(), factory(db), "2026-11-08", "2026-11-02")
    with pytest.raises(ValueError, match="group_by"):
        mcp_server.time_summary(make_config(), factory(db), "2026-11-02", "2026-11-08", "nope")  # type: ignore[arg-type]


def test_server_registers_four_tools(db: Path) -> None:
    server = mcp_server.build_server(make_config(), factory(db))
    tools = asyncio.run(server.list_tools())
    assert sorted(t.name for t in tools) == [
        "get_report",
        "list_projects",
        "search_work",
        "time_summary",
    ]


def test_deny_matching_agrees_with_report_builder(db: Path) -> None:
    """MCP and the PDF builder apply the same (case-insensitive) deny rule."""
    from worklens.periods import Period
    from worklens.report import build_report

    cfg = make_config()
    cfg.projects.deny_projects = ["DATA-*"]
    mcp_names = [r["name"] for r in mcp_server.list_projects(cfg, factory(db), None, None)]
    conn = connect(db)
    data = build_report(conn, cfg, Period(START, END, "week"), None, provider=None)
    conn.close()
    assert mcp_names == [p.ref.name for p in data.projects] == ["acme-portal"]
