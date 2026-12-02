"""Read-only MCP server (stdio) over the worklens index.

Tools never ingest, call an LLM, notify, or write to the DB: every call opens its own
short-lived read-only SQLite connection. Results carry project *names* only, never ids or
filesystem paths (project ids are root paths and stay local).
"""

from __future__ import annotations

import fnmatch
import json
import sqlite3
from collections import defaultdict
from collections.abc import Callable
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer

from worklens.commands import all_time, project_stats
from worklens.config import Config, data_dir
from worklens.digest.schema import ProjectDigest
from worklens.periods import Period, custom_period, resolve_tz
from worklens.projects import ProjectRef
from worklens.report.builder import feature_hours
from worklens.store import repo, search
from worklens.timeline import clip, merge_segments, round_half_hour, total_minutes

MAX_LIMIT = 100
NO_DB_HINT = "run `worklens init` or `worklens index backfill`"
NO_DIGEST = {"vi": "(chưa có digest)", "en": "(no digest)"}

ConnFactory = Callable[[], sqlite3.Connection | None]


def open_readonly(path: Path | None = None) -> sqlite3.Connection | None:
    """Open the store read-only; ``None`` if it does not exist or is not initialised."""
    path = Path(path) if path is not None else data_dir() / "worklens.db"
    if not path.is_file():
        return None
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=10)
    except sqlite3.Error:
        return None
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        if int(conn.execute("PRAGMA user_version").fetchone()[0]) < 1:
            conn.close()
            return None
    except sqlite3.Error:
        conn.close()
        return None
    return conn


@contextmanager
def _store(factory: ConnFactory) -> Any:
    conn = factory()
    if conn is None:
        yield None
        return
    with closing(conn):
        yield conn


def _unavailable() -> list[dict[str, Any]]:
    return [{"available": False, "hint": NO_DB_HINT}]


def _parse_date(value: str, name: str) -> date:
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise ValueError(
            f"{name} must be a local date in YYYY-MM-DD format, got {value!r}"
        ) from None


def _period(cfg: Config, from_date: str, to_date: str) -> Period:
    tz = resolve_tz(cfg.time.timezone)
    return custom_period(_parse_date(from_date, "from_date"), _parse_date(to_date, "to_date"), tz)


def _optional_bounds(
    cfg: Config, from_date: str | None, to_date: str | None
) -> tuple[datetime | None, datetime | None]:
    tz = resolve_tz(cfg.time.timezone)
    start = end = None
    if from_date:
        start = custom_period(
            _parse_date(from_date, "from_date"), _parse_date(from_date, "from_date"), tz
        ).start
    if to_date:
        end = custom_period(
            _parse_date(to_date, "to_date"), _parse_date(to_date, "to_date"), tz
        ).end
    if start is not None and end is not None and end <= start:
        raise ValueError("to_date is before from_date")
    return start, end


def _denied(cfg: Config, name: str, pid: str) -> bool:
    return any(
        fnmatch.fnmatchcase(name, p) or fnmatch.fnmatchcase(pid, p)
        for p in cfg.projects.deny_projects
    )


def _refs(conn: sqlite3.Connection, cfg: Config) -> list[ProjectRef]:
    return [r for r in repo.list_projects(conn) if not _denied(cfg, r.name, r.id)]


def _day(dt: datetime, cfg: Config) -> str:
    return dt.astimezone(resolve_tz(cfg.time.timezone)).date().isoformat()


def _clamp(limit: int) -> int:
    return max(1, min(int(limit), MAX_LIMIT))


def _period_for_listing(
    conn: sqlite3.Connection, cfg: Config, from_date: str | None, to_date: str | None
) -> Period | None:
    if from_date and to_date:
        return _period(cfg, from_date, to_date)
    if not from_date and not to_date:
        return all_time(conn, cfg)
    base = all_time(conn, cfg)
    if base is None:
        return None
    tz = resolve_tz(cfg.time.timezone)
    start = _parse_date(from_date, "from_date") if from_date else base.start.astimezone(tz).date()
    end = _parse_date(to_date, "to_date") if to_date else (base.end - timedelta(days=1)).date()
    return custom_period(start, end, tz)


# --- tools -----------------------------------------------------------------------------------


def search_work(
    cfg: Config,
    factory: ConnFactory,
    query: str,
    project: str | None = None,
    type: str | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    start, end = _optional_bounds(cfg, from_date, to_date)
    n = _clamp(limit)
    with _store(factory) as conn:
        if conn is None:
            return _unavailable()
        # deny-listed hits are dropped after the query, so over-fetch to still fill `limit`
        fetch = MAX_LIMIT if cfg.projects.deny_projects else n
        hits = search.search(
            conn, query, project=project, type=type, start=start, end=end, limit=fetch
        )
        out: list[dict[str, Any]] = []
        for h in hits:
            if _denied(cfg, h.project, h.project_id):
                continue
            out.append(
                {
                    "project": h.project,
                    "type": h.type,
                    "title": h.title,
                    "snippet": h.snippet,
                    "from": _day(h.period_start, cfg),
                    "to": _day(h.period_end - timedelta(days=1), cfg),
                }
            )
        return out[:n]


def list_projects(
    cfg: Config, factory: ConnFactory, from_date: str | None = None, to_date: str | None = None
) -> list[dict[str, Any]]:
    with _store(factory) as conn:
        if conn is None:
            return _unavailable()
        period = _period_for_listing(conn, cfg, from_date, to_date)
        if period is None:
            return []
        return [
            {
                "name": s.name,
                "sessions": s.sessions,
                "hours": round_half_hour(s.hours * 60.0),
            }
            for s in project_stats(conn, cfg, period)
        ]


def get_report(
    cfg: Config,
    factory: ConnFactory,
    from_date: str,
    to_date: str,
    project: str | None = None,
) -> dict[str, Any]:
    period = _period(cfg, from_date, to_date)
    miss: dict[str, Any] = {
        "available": False,
        "hint": f"worklens report --from {from_date} --to {to_date}",
    }
    with _store(factory) as conn:
        if conn is None:
            return {"available": False, "hint": NO_DB_HINT}
        refs = [r for r in _refs(conn, cfg) if project is None or project in (r.name, r.id)]
        projects: list[dict[str, Any]] = []
        for ref in refs:
            text = repo.latest_digest_for(conn, ref.id, period.start, period.end)
            if text is None:
                continue
            try:
                digest = json.loads(text)
            except ValueError:
                continue
            digest["project"] = ref.name
            projects.append({"project": ref.name, "digest": digest})
        if not projects:
            return miss
        return {"available": True, "projects": projects}


def time_summary(
    cfg: Config,
    factory: ConnFactory,
    from_date: str,
    to_date: str,
    group_by: Literal["project", "feature"] = "project",
) -> list[dict[str, Any]]:
    if group_by not in ("project", "feature"):
        raise ValueError("group_by must be 'project' or 'feature'")
    period = _period(cfg, from_date, to_date)
    with _store(factory) as conn:
        if conn is None:
            return _unavailable()
        stats = project_stats(conn, cfg, period)
        if group_by == "project":
            return [
                {
                    "project": s.name,
                    "hours": round_half_hour(s.hours * 60.0),
                    "sessions": s.sessions,
                }
                for s in stats
            ]
        lang = cfg.report.language
        rows: list[dict[str, Any]] = []
        for s in stats:
            text = repo.latest_digest_for(conn, s.id, period.start, period.end)
            digest = _load_digest(text)
            if digest is None:
                rows.append(
                    {
                        "project": s.name,
                        "feature": NO_DIGEST[lang],
                        "hours": round_half_hour(s.hours * 60.0),
                    }
                )
                continue
            by_session = {
                sid: merge_segments(clip(segs, period))
                for sid, segs in repo.segments_by_session_in(
                    conn, period.start, period.end, s.id
                ).items()
            }
            hours = {sid: total_minutes(segs) / 60.0 for sid, segs in by_session.items()}
            per_feature: dict[str, float] = defaultdict(float)
            for name, h in feature_hours(digest, hours).items():
                per_feature[name] += h
            rows.extend(
                {"project": s.name, "feature": n, "hours": round_half_hour(h * 60.0)}
                for n, h in sorted(per_feature.items(), key=lambda kv: -kv[1])
            )
        return rows


def _load_digest(text: str | None) -> ProjectDigest | None:
    if text is None:
        return None
    try:
        return ProjectDigest.model_validate_json(text)
    except ValueError:
        return None


# --- server ----------------------------------------------------------------------------------


def build_server(cfg: Config, factory: ConnFactory | None = None) -> MCPServer:
    """FastMCP-style server named ``worklens`` exposing the four read-only tools."""
    fac: ConnFactory = factory or open_readonly
    server = MCPServer("worklens")

    @server.tool(name="search_work")
    def search_work_tool(
        query: str,
        project: str | None = None,
        type: str | None = None,
        from_date: str | None = None,
        to_date: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Full-text search over summarized work (features, bugfixes, techniques, research...).

        `type` is one of feature|bugfix|technique|research|growth|blocker|next_step.
        Dates are local YYYY-MM-DD (inclusive). `limit` is capped at 100.
        """
        return search_work(cfg, fac, query, project, type, from_date, to_date, limit)

    @server.tool(name="list_projects")
    def list_projects_tool(
        from_date: str | None = None, to_date: str | None = None
    ) -> list[dict[str, Any]]:
        """Projects with activity (name, sessions, hours rounded to 0.5) in an optional range."""
        return list_projects(cfg, fac, from_date, to_date)

    @server.tool(name="get_report")
    def get_report_tool(from_date: str, to_date: str, project: str | None = None) -> dict[str, Any]:
        """Cached work digest JSON for the exact period (local YYYY-MM-DD, inclusive).

        Never generates anything; if nothing is cached the result says which command to run.
        """
        return get_report(cfg, fac, from_date, to_date, project)

    @server.tool(name="time_summary")
    def time_summary_tool(
        from_date: str, to_date: str, group_by: Literal["project", "feature"] = "project"
    ) -> list[dict[str, Any]]:
        """Active hours (rounded to 0.5) per project or per feature for a date range."""
        return time_summary(cfg, fac, from_date, to_date, group_by)

    return server


def serve(cfg: Config) -> None:
    build_server(cfg).run("stdio")
