"""Incremental ingest: new transcript lines -> redacted session briefs in the store (spec 6.1a).

Raw transcript text is never stored; only briefs built by :func:`build_brief` (which
redacts every string), activity segments and session metadata. The Claude directory is
only ever read.
"""

from __future__ import annotations

import fnmatch
import json
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from worklens.config import Config, claude_projects_dir
from worklens.digest.extract import bridge_segment, build_brief, merge_briefs
from worklens.ingest.locate import iter_transcript_files
from worklens.ingest.models import Event, ParseResult
from worklens.ingest.parser import parse_file
from worklens.projects import GitRunner, ProjectRef, resolve_project
from worklens.redact import redact_text
from worklens.store import repo
from worklens.timeline import Segment, merge_segments, segments_from_timestamps, total_minutes

LAST_INGEST_KEY = "last_ingest"


@dataclass(frozen=True)
class IngestStats:
    files: int
    new_events: int
    bad_lines: int


class _Resolver:
    """cwd -> project, cached in memory and in the ``cwd_map`` table."""

    def __init__(self, conn: sqlite3.Connection, cfg: Config, git_runner: GitRunner | None):
        self._conn = conn
        self._aliases = dict(cfg.projects.aliases)
        self._deny = list(cfg.projects.deny_projects)
        self._git_runner = git_runner
        known = repo.list_projects(conn)
        self._names = {p.id: p.name for p in known}
        self._roots = [p.id for p in known if not p.id.startswith("alias:")]
        self._cache: dict[str, ProjectRef] = {}
        self._pending: dict[str, str] = {}

    def resolve(self, cwd: str) -> ProjectRef | None:
        """The project for ``cwd``; None when unknown (empty cwd) or denied."""
        ref = self._cache.get(cwd)
        if ref is None:
            pid = repo.get_cwd_map(self._conn, cwd)
            if pid is not None and pid in self._names:
                ref = ProjectRef(pid, self._names[pid])
            else:
                ref = resolve_project(
                    cwd,
                    aliases=self._aliases,
                    known_roots=self._roots,
                    git_runner=self._git_runner,
                )
                if ref.id:
                    self._pending[cwd] = ref.id
                    if ref.id not in self._names and not ref.id.startswith("alias:"):
                        self._roots.append(ref.id)
                    self._names[ref.id] = ref.name
            self._cache[cwd] = ref
        if not ref.id or self.denied(ref):
            return None
        return ref

    def denied(self, ref: ProjectRef) -> bool:
        return any(
            fnmatch.fnmatchcase(ref.name, pat) or fnmatch.fnmatchcase(ref.id, pat)
            for pat in self._deny
        )

    def flush(self) -> None:
        """Persist newly resolved cwds (call inside the file's transaction)."""
        for cwd, pid in self._pending.items():
            repo.set_cwd_map(self._conn, cwd, pid)
        self._pending.clear()


def _project_root(project_id: str) -> str | None:
    return None if not project_id or project_id.startswith("alias:") else project_id


def _clip(segs: Iterable[Segment], lo: datetime, hi: datetime) -> list[Segment]:
    out: list[Segment] = []
    for s in segs:
        start, end = max(s.start, lo), min(s.end, hi)
        if start < end:
            out.append(Segment(start, end))
    return out


def _group(events: list[Event]) -> dict[str, list[Event]]:
    """Events by session, skipping empty cwds and duplicate uuids; each list time-sorted."""
    seen: set[str] = set()
    groups: dict[str, list[Event]] = {}
    for e in events:
        if not e.cwd.strip():
            continue
        if e.uuid:
            if e.uuid in seen:
                continue
            seen.add(e.uuid)
        groups.setdefault(e.session_id, []).append(e)
    for evs in groups.values():
        evs.sort(key=lambda e: e.ts)
    return groups


def _store_session(
    conn: sqlite3.Connection,
    cfg: Config,
    project: ProjectRef,
    events: list[Event],
    title: str | None,
) -> None:
    sid = events[0].session_id
    idle, tail = cfg.time.idle_gap_minutes, cfg.time.tail_minutes
    existing = repo.get_session(conn, sid)
    if title is None and existing is not None:
        title = existing.ai_title
    # Last event stored by an earlier chunk: a short gap across the ingest boundary is
    # still active time (merge_segments absorbs the overlap with that chunk's tail).
    prev = repo.latest_chunk_end(conn, sid, at_or_before=events[0].ts)
    bridge = bridge_segment(prev, events[0].ts, idle)
    brief = build_brief(
        events,
        project=project,
        ai_title=title,
        extra_patterns=cfg.redact.extra_patterns,
        redact_emails=cfg.redact.redact_emails,
        idle_gap_min=idle,
        tail_min=tail,
        prev_event_ts=prev,
    )
    repo.upsert_project(conn, project)
    segs = segments_from_timestamps([e.ts for e in events], idle, tail)
    if bridge is not None:
        segs.append(bridge)
    repo.add_segments(conn, sid, project.id, segs)
    old = repo.get_brief(conn, sid, brief.start)
    if old is not None and old != brief:
        # Same (session, chunk_start) from another file (e.g. a subagent transcript): merge.
        lo = min(old.start, brief.start)
        if bridge is not None:
            lo = min(lo, bridge.start + timedelta(minutes=tail))
        hi = max(old.end, brief.end) + timedelta(minutes=tail)
        active = total_minutes(merge_segments(_clip(repo.segments_for_session(conn, sid), lo, hi)))
        brief = merge_briefs(old, brief, active_minutes=active)
    repo.add_brief(conn, brief, brief.start, brief.end)
    session_minutes = total_minutes(merge_segments(repo.segments_for_session(conn, sid)))
    repo.upsert_session(
        conn,
        repo.SessionRow(
            id=sid,
            project_id=project.id,
            start=events[0].ts,
            end=events[-1].ts,
            active_minutes=session_minutes,
            ai_title=brief.ai_title,
            branch=brief.branch,
        ),
    )


def _ingest_file(
    conn: sqlite3.Connection, cfg: Config, path: Path, resolver: _Resolver
) -> tuple[int, int] | None:
    """Ingest the new part of one file; returns (new_events, bad_lines) or None if skipped."""
    key = str(path)
    try:
        st = path.stat()
    except OSError:
        return None
    state = repo.get_ingest_state(conn, key)
    if state is not None and state.size == st.st_size and state.mtime == st.st_mtime:
        return None
    rescan = state is not None and st.st_size < state.offset
    start = 0 if state is None or rescan else state.offset
    try:
        result: ParseResult = parse_file(path, start)
    except OSError:
        return None

    # Resolve projects before taking the write lock (may call git).
    plans: list[tuple[ProjectRef, list[Event]]] = []
    for evs in _group(result.events).values():
        project = resolver.resolve(evs[0].cwd)
        if project is not None:
            plans.append((project, evs))

    stored = 0
    stored_sids: set[str] = set()
    with repo._tx(conn):
        resolver.flush()
        for project, evs in plans:
            sid = evs[0].session_id
            if rescan:
                cutoff = repo.latest_chunk_end(conn, sid)
                if cutoff is not None:
                    evs = [e for e in evs if e.ts > cutoff]
            if not evs:
                continue
            _store_session(conn, cfg, project, evs, result.ai_titles.get(sid))
            stored += len(evs)
            stored_sids.add(sid)
        for sid, title in result.ai_titles.items():
            existing = None if sid in stored_sids else repo.get_session(conn, sid)
            if existing is not None:
                redacted = redact_text(
                    title,
                    project_root=_project_root(existing.project_id),
                    extra_patterns=cfg.redact.extra_patterns,
                    redact_emails=cfg.redact.redact_emails,
                )
                repo.update_session_title(conn, sid, redacted)
        repo.set_ingest_state(
            conn, repo.IngestState(key, st.st_size, st.st_mtime, result.end_offset)
        )
    return stored, result.bad_lines


def ingest_incremental(
    conn: sqlite3.Connection,
    cfg: Config,
    *,
    progress: Callable[[int, int], None] | None = None,
    git_runner: GitRunner | None = None,
) -> IngestStats:
    """Ingest every changed transcript file below the Claude projects dir.

    Each file is committed in its own transaction together with its new offset, so an
    interrupted run never advances an offset without the data it covers.
    """
    paths = list(iter_transcript_files(claude_projects_dir(cfg)))
    resolver = _Resolver(conn, cfg, git_runner)
    files = new_events = bad_lines = 0
    for done, path in enumerate(paths, 1):
        res = _ingest_file(conn, cfg, path, resolver)
        if res is not None:
            files += 1
            new_events += res[0]
            bad_lines += res[1]
        if progress is not None:
            progress(done, len(paths))
    stats = IngestStats(files=files, new_events=new_events, bad_lines=bad_lines)
    repo.set_meta(
        conn,
        LAST_INGEST_KEY,
        json.dumps(
            {
                "at": datetime.now(UTC).isoformat(),
                "files": files,
                "new_events": new_events,
                "bad_lines": bad_lines,
            }
        ),
    )
    return stats
