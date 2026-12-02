"""Repository functions: pure functions over a ``sqlite3.Connection``."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from worklens.digest.brief import SessionBrief
from worklens.projects import ProjectRef
from worklens.timeline import Segment


def _ts(dt: datetime) -> str:
    """Aware datetime -> fixed-width UTC text (string order == time order)."""
    if dt.tzinfo is None:
        raise ValueError("naive datetime is not allowed")
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")


def _load(s: str) -> datetime:
    return datetime.fromisoformat(s).astimezone(UTC)


def _now() -> datetime:
    return datetime.now(UTC)


@contextmanager
def _tx(conn: sqlite3.Connection) -> Iterator[None]:
    """Transaction; joins an already-open one instead of nesting."""
    if conn.in_transaction:
        yield
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def _in_clause(col: str, ids: list[str] | None) -> tuple[str, list[str]]:
    if ids is None:
        return "", []
    if not ids:
        return " AND 0", []
    return f" AND {col} IN ({','.join('?' * len(ids))})", list(ids)


# --- projects / cwd map -------------------------------------------------------


def upsert_project(conn: sqlite3.Connection, ref: ProjectRef) -> None:
    with _tx(conn):
        conn.execute(
            "INSERT INTO projects(id, name) VALUES (?, ?) "
            "ON CONFLICT(id) DO UPDATE SET name = excluded.name",
            (ref.id, ref.name),
        )


def list_projects(conn: sqlite3.Connection) -> list[ProjectRef]:
    return [
        ProjectRef(r["id"], r["name"])
        for r in conn.execute("SELECT * FROM projects ORDER BY name, id")
    ]


def get_cwd_map(conn: sqlite3.Connection, cwd: str) -> str | None:
    r = conn.execute("SELECT project_id FROM cwd_map WHERE cwd = ?", (cwd,)).fetchone()
    return None if r is None else str(r[0])


def set_cwd_map(conn: sqlite3.Connection, cwd: str, project_id: str) -> None:
    with _tx(conn):
        conn.execute(
            "INSERT INTO cwd_map(cwd, project_id) VALUES (?, ?) "
            "ON CONFLICT(cwd) DO UPDATE SET project_id = excluded.project_id",
            (cwd, project_id),
        )


# --- meta ---------------------------------------------------------------------


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    r = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return None if r is None else str(r[0])


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    with _tx(conn):
        conn.execute(
            "INSERT INTO meta(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


# --- ingest state -------------------------------------------------------------


@dataclass(frozen=True)
class IngestState:
    file_path: str
    size: int
    mtime: float
    offset: int


def get_ingest_state(conn: sqlite3.Connection, file_path: str) -> IngestState | None:
    r = conn.execute("SELECT * FROM ingest_state WHERE file_path = ?", (file_path,)).fetchone()
    if r is None:
        return None
    return IngestState(r["file_path"], r["size"], r["mtime"], r["offset"])


def set_ingest_state(conn: sqlite3.Connection, st: IngestState) -> None:
    with _tx(conn):
        conn.execute(
            'INSERT INTO ingest_state(file_path, size, mtime, "offset") VALUES (?,?,?,?) '
            "ON CONFLICT(file_path) DO UPDATE SET size=excluded.size, mtime=excluded.mtime, "
            '"offset"=excluded."offset"',
            (st.file_path, st.size, st.mtime, st.offset),
        )


# --- sessions -----------------------------------------------------------------


@dataclass(frozen=True)
class SessionRow:
    id: str
    project_id: str
    start: datetime
    end: datetime
    active_minutes: float
    ai_title: str | None
    branch: str | None


def upsert_session(conn: sqlite3.Connection, row: SessionRow) -> None:
    with _tx(conn):
        conn.execute(
            'INSERT INTO sessions(id, project_id, start, "end", active_minutes, ai_title, branch) '
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
            "project_id = excluded.project_id, "
            "start = MIN(start, excluded.start), "
            '"end" = MAX("end", excluded."end"), '
            "active_minutes = excluded.active_minutes, "
            "ai_title = COALESCE(excluded.ai_title, ai_title), "
            "branch = COALESCE(excluded.branch, branch)",
            (
                row.id,
                row.project_id,
                _ts(row.start),
                _ts(row.end),
                row.active_minutes,
                row.ai_title,
                row.branch,
            ),
        )


def _session(r: sqlite3.Row) -> SessionRow:
    return SessionRow(
        r["id"],
        r["project_id"],
        _load(r["start"]),
        _load(r["end"]),
        r["active_minutes"],
        r["ai_title"],
        r["branch"],
    )


def get_session(conn: sqlite3.Connection, session_id: str) -> SessionRow | None:
    r = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    return None if r is None else _session(r)


def update_session_title(conn: sqlite3.Connection, session_id: str, ai_title: str) -> None:
    with _tx(conn):
        conn.execute("UPDATE sessions SET ai_title = ? WHERE id = ?", (ai_title, session_id))


def sessions_in(
    conn: sqlite3.Connection, start: datetime, end: datetime, project_ids: list[str] | None
) -> list[SessionRow]:
    extra, args = _in_clause("project_id", project_ids)
    rows = conn.execute(
        'SELECT * FROM sessions WHERE start < ? AND "end" >= ?' + extra + " ORDER BY start, id",
        [_ts(end), _ts(start), *args],
    )
    return [_session(r) for r in rows]


# --- briefs -------------------------------------------------------------------


def add_brief(
    conn: sqlite3.Connection, brief: SessionBrief, chunk_start: datetime, chunk_end: datetime
) -> None:
    with _tx(conn):
        conn.execute(
            "INSERT INTO session_briefs(session_id, chunk_start, chunk_end, project_id, json) "
            "VALUES (?,?,?,?,?) ON CONFLICT(session_id, chunk_start) DO UPDATE SET "
            "chunk_end = excluded.chunk_end, project_id = excluded.project_id, "
            "json = excluded.json",
            (brief.session_id, _ts(chunk_start), _ts(chunk_end), brief.project_id, brief.to_json()),
        )


def get_brief(
    conn: sqlite3.Connection, session_id: str, chunk_start: datetime
) -> SessionBrief | None:
    r = conn.execute(
        "SELECT json FROM session_briefs WHERE session_id = ? AND chunk_start = ?",
        (session_id, _ts(chunk_start)),
    ).fetchone()
    return None if r is None else SessionBrief.from_json(r["json"])


def latest_chunk_end(
    conn: sqlite3.Connection, session_id: str, at_or_before: datetime | None = None
) -> datetime | None:
    """Latest stored ``chunk_end`` of a session (optionally only those <= ``at_or_before``)."""
    sql = "SELECT MAX(chunk_end) FROM session_briefs WHERE session_id = ?"
    args = [session_id]
    if at_or_before is not None:
        sql += " AND chunk_end <= ?"
        args.append(_ts(at_or_before))
    r = conn.execute(sql, args).fetchone()
    return None if r[0] is None else _load(r[0])


def briefs_in(
    conn: sqlite3.Connection, start: datetime, end: datetime, project_ids: list[str] | None
) -> list[SessionBrief]:
    extra, args = _in_clause("project_id", project_ids)
    rows = conn.execute(
        "SELECT json FROM session_briefs WHERE chunk_start < ? AND chunk_end >= ?"
        + extra
        + " ORDER BY chunk_start, session_id",
        [_ts(end), _ts(start), *args],
    )
    return [SessionBrief.from_json(r["json"]) for r in rows]


# --- segments -----------------------------------------------------------------


def add_segments(
    conn: sqlite3.Connection, session_id: str, project_id: str, segs: Iterable[Segment]
) -> None:
    with _tx(conn):
        conn.executemany(
            'INSERT OR IGNORE INTO activity_segments(session_id, project_id, start, "end") '
            "VALUES (?,?,?,?)",
            [(session_id, project_id, _ts(s.start), _ts(s.end)) for s in segs],
        )


def segments_for_session(conn: sqlite3.Connection, session_id: str) -> list[Segment]:
    rows = conn.execute(
        'SELECT start, "end" FROM activity_segments WHERE session_id = ? ORDER BY start, "end"',
        (session_id,),
    )
    return [Segment(_load(r["start"]), _load(r["end"])) for r in rows]


def _segment_rows(
    conn: sqlite3.Connection, start: datetime, end: datetime, project_id: str | None
) -> list[sqlite3.Row]:
    sql = 'SELECT * FROM activity_segments WHERE start < ? AND "end" > ?'
    args: list[str] = [_ts(end), _ts(start)]
    if project_id is not None:
        sql += " AND project_id = ?"
        args.append(project_id)
    return conn.execute(sql + ' ORDER BY start, "end", session_id', args).fetchall()


def segments_in(
    conn: sqlite3.Connection, start: datetime, end: datetime, project_id: str | None
) -> list[Segment]:
    return [
        Segment(_load(r["start"]), _load(r["end"]))
        for r in _segment_rows(conn, start, end, project_id)
    ]


def segments_by_session_in(
    conn: sqlite3.Connection, start: datetime, end: datetime, project_id: str | None
) -> dict[str, list[Segment]]:
    out: dict[str, list[Segment]] = {}
    for r in _segment_rows(conn, start, end, project_id):
        out.setdefault(r["session_id"], []).append(Segment(_load(r["start"]), _load(r["end"])))
    return out


# --- digests ------------------------------------------------------------------


def get_digest(conn: sqlite3.Connection, key: str) -> str | None:
    r = conn.execute("SELECT json FROM digests WHERE key = ?", (key,)).fetchone()
    return None if r is None else str(r[0])


def put_digest(
    conn: sqlite3.Connection,
    key: str,
    project_id: str,
    period_start: datetime,
    period_end: datetime,
    input_hash: str,
    json_text: str,
) -> None:
    with _tx(conn):
        conn.execute(
            "INSERT INTO digests(key, project_id, period_start, period_end, input_hash, "
            "json, created_at) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET project_id=excluded.project_id, "
            "period_start=excluded.period_start, period_end=excluded.period_end, "
            "input_hash=excluded.input_hash, json=excluded.json, created_at=excluded.created_at",
            (
                key,
                project_id,
                _ts(period_start),
                _ts(period_end),
                input_hash,
                json_text,
                _ts(_now()),
            ),
        )


def latest_digest_for(
    conn: sqlite3.Connection, project_id: str, period_start: datetime, period_end: datetime
) -> str | None:
    r = conn.execute(
        "SELECT json FROM digests WHERE project_id = ? AND period_start = ? AND period_end = ? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (project_id, _ts(period_start), _ts(period_end)),
    ).fetchone()
    return None if r is None else str(r[0])


# --- items --------------------------------------------------------------------

ItemType = Literal["feature", "bugfix", "technique", "research", "growth", "blocker", "next_step"]


@dataclass(frozen=True)
class Item:
    type: ItemType
    title: str
    body: str
    evidence: list[str]


def _delete_items(conn: sqlite3.Connection, where: str, args: Sequence[object]) -> int:
    ids = [r[0] for r in conn.execute(f"SELECT id FROM items WHERE {where}", args)]
    for i in range(0, len(ids), 500):
        chunk = ids[i : i + 500]
        marks = ",".join("?" * len(chunk))
        conn.execute(f"DELETE FROM items_fts WHERE item_id IN ({marks})", chunk)
        conn.execute(f"DELETE FROM items WHERE id IN ({marks})", chunk)
    return len(ids)


def replace_items(
    conn: sqlite3.Connection,
    project_id: str,
    period_start: datetime,
    period_end: datetime,
    items: Sequence[Item],
) -> None:
    from worklens.store.search import fold

    ps, pe = _ts(period_start), _ts(period_end)
    with _tx(conn):
        _delete_items(
            conn, "project_id = ? AND period_start = ? AND period_end = ?", (project_id, ps, pe)
        )
        for it in items:
            cur = conn.execute(
                "INSERT INTO items(project_id, period_start, period_end, type, title, body, "
                "evidence_json) "
                "VALUES (?,?,?,?,?,?,?)",
                (
                    project_id,
                    ps,
                    pe,
                    it.type,
                    it.title,
                    it.body,
                    json.dumps(it.evidence, ensure_ascii=False),
                ),
            )
            conn.execute(
                "INSERT INTO items_fts(title, body, item_id) VALUES (?,?,?)",
                (fold(it.title), fold(it.body), cur.lastrowid),
            )


# --- reports ------------------------------------------------------------------


@dataclass
class ReportRow:
    id: int
    schedule_name: str | None
    kind: str
    period_start: datetime
    period_end: datetime
    projects: list[str] | None
    pdf_path: str | None
    status: str
    error: str | None
    created_at: datetime
    sent_at: datetime | None
    local_start: str | None = None
    local_end: str | None = None


def _report(r: sqlite3.Row) -> ReportRow:
    return ReportRow(
        id=r["id"],
        schedule_name=r["schedule_name"],
        kind=r["kind"],
        period_start=_load(r["period_start"]),
        period_end=_load(r["period_end"]),
        projects=None if r["projects_json"] is None else list(json.loads(r["projects_json"])),
        pdf_path=r["pdf_path"],
        status=r["status"],
        error=r["error"],
        created_at=_load(r["created_at"]),
        sent_at=None if r["sent_at"] is None else _load(r["sent_at"]),
        local_start=r["local_start"],
        local_end=r["local_end"],
    )


def record_report(
    conn: sqlite3.Connection,
    *,
    schedule_name: str | None,
    kind: Literal["scheduled", "manual"],
    period_start: datetime,
    period_end: datetime,
    projects: list[str] | None,
    pdf_path: str | None,
    status: str,
    error: str | None = None,
    local_dates: tuple[str, str] | None = None,
) -> int:
    """Insert a report row. ``local_dates`` = the period's local (first day, end day) ISO
    dates (end exclusive), used to match scheduled periods across time-zone changes."""
    ls, le = local_dates if local_dates is not None else (None, None)
    with _tx(conn):
        cur = conn.execute(
            "INSERT INTO reports(schedule_name, kind, period_start, period_end, projects_json, "
            "pdf_path, status, error, created_at, local_start, local_end) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                schedule_name,
                kind,
                _ts(period_start),
                _ts(period_end),
                None if projects is None else json.dumps(projects),
                pdf_path,
                status,
                error,
                _ts(_now()),
                ls,
                le,
            ),
        )
    assert cur.lastrowid is not None
    return cur.lastrowid


def get_report_row(
    conn: sqlite3.Connection, schedule_name: str, period_start: datetime, period_end: datetime
) -> ReportRow | None:
    r = conn.execute(
        "SELECT * FROM reports WHERE schedule_name = ? AND period_start = ? AND period_end = ?",
        (schedule_name, _ts(period_start), _ts(period_end)),
    ).fetchone()
    return None if r is None else _report(r)


def get_report_row_by_local_dates(
    conn: sqlite3.Connection, schedule_name: str, local_start: str, local_end: str
) -> ReportRow | None:
    """The newest report row of ``schedule_name`` recorded for these local period dates."""
    r = conn.execute(
        "SELECT * FROM reports WHERE schedule_name = ? AND local_start = ? AND local_end = ? "
        "ORDER BY id DESC LIMIT 1",
        (schedule_name, local_start, local_end),
    ).fetchone()
    return None if r is None else _report(r)


def max_legacy_delivered_end(conn: sqlite3.Connection, schedule_name: str) -> datetime | None:
    """Latest period end of a delivered (sent/empty_sent) row of ``schedule_name`` recorded
    before schema v3 (no local dates)."""
    r = conn.execute(
        "SELECT MAX(period_end) FROM reports WHERE schedule_name = ? AND local_start IS NULL "
        "AND status IN ('sent','empty_sent')",
        (schedule_name,),
    ).fetchone()
    return None if r[0] is None else _load(r[0])


def reports_with_status(
    conn: sqlite3.Connection, schedule_name: str, status: str
) -> list[ReportRow]:
    rows = conn.execute(
        "SELECT * FROM reports WHERE schedule_name = ? AND status = ? ORDER BY period_start, id",
        (schedule_name, status),
    )
    return [_report(r) for r in rows]


def last_report(conn: sqlite3.Connection, schedule_name: str) -> ReportRow | None:
    """The report row of ``schedule_name`` with the latest period (None if never run)."""
    r = conn.execute(
        "SELECT * FROM reports WHERE schedule_name = ? ORDER BY period_end DESC, id DESC LIMIT 1",
        (schedule_name,),
    ).fetchone()
    return None if r is None else _report(r)


def update_report_status(
    conn: sqlite3.Connection,
    report_id: int,
    status: str,
    *,
    error: str | None = None,
    pdf_path: str | None = None,
    sent_at: datetime | None = None,
) -> None:
    with _tx(conn):
        conn.execute(
            "UPDATE reports SET status = ?, error = ?, pdf_path = COALESCE(?, pdf_path), "
            "sent_at = COALESCE(?, sent_at) WHERE id = ?",
            (status, error, pdf_path, None if sent_at is None else _ts(sent_at), report_id),
        )


def sent_report_exists(
    conn: sqlite3.Connection, schedule_name: str, period_start: datetime, period_end: datetime
) -> bool:
    r = conn.execute(
        "SELECT 1 FROM reports WHERE schedule_name = ? AND period_start = ? AND period_end = ? "
        "AND status IN ('sent','empty_sent') LIMIT 1",
        (schedule_name, _ts(period_start), _ts(period_end)),
    ).fetchone()
    return r is not None


# --- retention ----------------------------------------------------------------


def earliest_ingested(conn: sqlite3.Connection) -> datetime | None:
    r = conn.execute("SELECT MIN(start) FROM sessions").fetchone()
    return None if r[0] is None else _load(r[0])


def purge_before(conn: sqlite3.Connection, dt: datetime) -> int:
    """Delete indexed data that ended before ``dt``.

    Scheduled report rows are kept: they hold no session content and are the delivery
    ledger that stops ``run-due`` from re-sending periods it already delivered.
    """
    cut = _ts(dt)
    total = 0
    with _tx(conn):
        total += _delete_items(conn, "period_end < ?", (cut,))
        for table, col in (
            ("session_briefs", "chunk_end"),
            ("activity_segments", '"end"'),
            ("sessions", '"end"'),
            ("digests", "period_end"),
        ):
            total += conn.execute(f"DELETE FROM {table} WHERE {col} < ?", (cut,)).rowcount
        total += conn.execute(
            "DELETE FROM reports WHERE period_end < ? AND schedule_name IS NULL", (cut,)
        ).rowcount
    return total
