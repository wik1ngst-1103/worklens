"""Connection setup and schema migrations (``PRAGMA user_version``)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from worklens.config import data_dir

_V1 = """
CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE cwd_map (cwd TEXT PRIMARY KEY, project_id TEXT NOT NULL);
CREATE TABLE ingest_state (
    file_path TEXT PRIMARY KEY, size INTEGER NOT NULL,
    mtime REAL NOT NULL, "offset" INTEGER NOT NULL
);
CREATE TABLE sessions (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, start TEXT NOT NULL, "end" TEXT NOT NULL,
    active_minutes REAL NOT NULL DEFAULT 0, ai_title TEXT, branch TEXT
);
CREATE INDEX idx_sessions_project ON sessions(project_id, start);
CREATE TABLE session_briefs (
    session_id TEXT NOT NULL, chunk_start TEXT NOT NULL, chunk_end TEXT NOT NULL,
    project_id TEXT NOT NULL, json TEXT NOT NULL,
    PRIMARY KEY (session_id, chunk_start)
);
CREATE INDEX idx_briefs_project ON session_briefs(project_id, chunk_start);
CREATE TABLE activity_segments (
    session_id TEXT NOT NULL, project_id TEXT NOT NULL, start TEXT NOT NULL, "end" TEXT NOT NULL,
    UNIQUE (session_id, start, "end")
);
CREATE INDEX idx_segments_project ON activity_segments(project_id, start);
CREATE TABLE digests (
    key TEXT PRIMARY KEY, project_id TEXT NOT NULL, period_start TEXT NOT NULL,
    period_end TEXT NOT NULL, input_hash TEXT NOT NULL, json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT, schedule_name TEXT,
    kind TEXT NOT NULL, period_start TEXT NOT NULL, period_end TEXT NOT NULL,
    projects_json TEXT, pdf_path TEXT,
    status TEXT NOT NULL CHECK (status IN ('generated','sent','send_failed','failed','empty_sent')),
    error TEXT, created_at TEXT NOT NULL, sent_at TEXT
);
CREATE UNIQUE INDEX idx_reports_schedule_period
    ON reports(schedule_name, period_start, period_end) WHERE schedule_name IS NOT NULL;
CREATE TABLE items (
    id INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL,
    period_start TEXT NOT NULL, period_end TEXT NOT NULL, type TEXT NOT NULL,
    title TEXT NOT NULL, body TEXT NOT NULL, evidence_json TEXT NOT NULL
);
CREATE INDEX idx_items_project ON items(project_id, period_start);
CREATE VIRTUAL TABLE items_fts USING fts5(
    title, body, item_id UNINDEXED, tokenize="unicode61 remove_diacritics 2"
);
"""

_V2 = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

# local (wall-clock) dates of a scheduled report's period, as computed when it was recorded:
# lets run-due recognise a delivered period after the time zone changed (UTC bounds move)
_V3 = """
ALTER TABLE reports ADD COLUMN local_start TEXT;
ALTER TABLE reports ADD COLUMN local_end TEXT;
CREATE INDEX idx_reports_schedule_local ON reports(schedule_name, local_start, local_end);
"""

MIGRATIONS: list[str] = [_V1, _V2, _V3]


def _check_fts5(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("CREATE VIRTUAL TABLE temp._fts5_probe USING fts5(x)")
        conn.execute("DROP TABLE temp._fts5_probe")
    except sqlite3.OperationalError as exc:
        raise RuntimeError(
            "This Python's SQLite build lacks FTS5 support, which worklens requires. "
            "Install a Python build with SQLite FTS5 enabled."
        ) from exc


def migrate(conn: sqlite3.Connection) -> None:
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    for i in range(version, len(MIGRATIONS)):
        conn.execute("BEGIN IMMEDIATE")
        try:
            # re-check under the write lock (another process may have migrated)
            if int(conn.execute("PRAGMA user_version").fetchone()[0]) > i:
                conn.execute("COMMIT")
                continue
            for stmt in _split(MIGRATIONS[i]):
                conn.execute(stmt)
            conn.execute(f"PRAGMA user_version = {i + 1}")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise


def _split(script: str) -> list[str]:
    return [s.strip() for s in script.split(";\n") if s.strip()]


def connect(path: Path | None = None) -> sqlite3.Connection:
    """Open (creating if needed) the store DB, with WAL, FKs and migrations applied."""
    if path is None:
        path = data_dir() / "worklens.db"
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, isolation_level=None)
    try:
        conn.row_factory = sqlite3.Row
        _check_fts5(conn)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        migrate(conn)
    except BaseException:
        conn.close()
        raise
    return conn
