"""Assemble :class:`ReportData` for a period from the store, git and (optionally) the LLM."""

from __future__ import annotations

import fnmatch
import re
import sqlite3
import unicodedata
from collections import defaultdict
from datetime import datetime, timedelta

from worklens import gitlog
from worklens.config import Config
from worklens.digest.pipeline import RedactOpts, build_period_summary, build_project_digest
from worklens.digest.schema import ProjectDigest
from worklens.llm.base import LLMProvider
from worklens.periods import Period
from worklens.projects import ProjectRef
from worklens.redact import redact_text
from worklens.report.model import (
    Appendix,
    CommitRow,
    ProjectSection,
    ReportData,
    ResearchRow,
    SessionRow,
    TechniqueRow,
    Totals,
)
from worklens.store import repo
from worklens.timeline import Segment, clip, merge_segments, total_minutes

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_MAX_SLUG = 40


def redact_opts(cfg: Config) -> RedactOpts:
    return RedactOpts(tuple(cfg.redact.extra_patterns), cfg.redact.redact_emails)


def _denied(ref: ProjectRef, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(ref.name, p) or fnmatch.fnmatch(ref.id, p) for p in patterns)


def _root(ref: ProjectRef) -> str | None:
    return None if not ref.id or ref.id.startswith("alias:") else ref.id


def _hours(segs: list[Segment]) -> float:
    return total_minutes(merge_segments(segs)) / 60.0


def _feature_hours(digest: ProjectDigest, session_hours: dict[str, float]) -> dict[str, float]:
    """Hours per feature: a session listed in k features contributes 1/k of its hours to each."""
    counts: dict[str, int] = defaultdict(int)
    for f in digest.features:
        for sid in set(f.sessions):
            counts[sid] += 1
    out: dict[str, float] = {}
    for f in digest.features:
        h = sum(session_hours.get(sid, 0.0) / counts[sid] for sid in set(f.sessions))
        out[f.name] = out.get(f.name, 0.0) + h
    return out


def _techniques(sections: list[ProjectSection]) -> list[TechniqueRow]:
    """Merge techniques across projects by case-insensitive name (first spelling wins)."""
    rows: dict[str, tuple[str, list[str], str]] = {}
    for s in sections:
        if s.digest is None:
            continue
        for tech in s.digest.techniques:
            name = tech.name.strip()
            if not name:
                continue
            key = name.casefold()
            where = f"{s.ref.name}: {tech.where.strip()}" if tech.where.strip() else s.ref.name
            if key not in rows:
                rows[key] = (name, [], "")
            n, wheres, purpose = rows[key]
            if where not in wheres:
                wheres.append(where)
            rows[key] = (n, wheres, purpose or tech.purpose.strip())
    return [TechniqueRow(n, w, p) for n, w, p in rows.values()]


def build_report(
    conn: sqlite3.Connection,
    cfg: Config,
    period: Period,
    project_ids: list[str] | None,
    *,
    provider: LLMProvider | None,
    now: datetime | None = None,
) -> ReportData:
    """Aggregate the report for ``period`` (all projects, or only ``project_ids``).

    Projects matching ``cfg.projects.deny_projects`` (fnmatch on name or id) are dropped.
    ``provider=None`` is ``--no-llm`` mode: no digests and no summary; the appendix
    (sessions + commits) is then ALWAYS included regardless of ``report.sections.appendix``,
    since otherwise the report would carry almost no content. Commits are only read when
    author e-mails are known (``git.author_emails`` or the global git e-mail): an empty
    author filter would pull in co-workers' commits. LLM errors propagate (``LLMError``).
    """
    lang = cfg.report.language
    opts = redact_opts(cfg)
    tz = period.start.tzinfo
    generated_at = (now or datetime.now(tz)).astimezone(tz)

    deny = cfg.projects.deny_projects
    wanted = None if project_ids is None else set(project_ids)
    refs = [
        r
        for r in repo.list_projects(conn)
        if (wanted is None or r.id in wanted) and not _denied(r, deny)
    ]

    sections: list[ProjectSection] = []
    all_segments: list[Segment] = []
    session_rows: list[SessionRow] = []
    commit_rows: list[CommitRow] = []
    active_sessions: set[str] = set()
    digests: list[ProjectDigest] = []
    titles = {
        s.id: s.ai_title
        for s in repo.sessions_in(conn, period.start, period.end, [r.id for r in refs])
    }
    emails = cfg.git.author_emails or gitlog.default_author_emails()
    want_appendix = provider is None or cfg.report.sections.appendix

    for ref in refs:
        by_session = {
            sid: merge_segments(clip(segs, period))
            for sid, segs in repo.segments_by_session_in(
                conn, period.start, period.end, ref.id
            ).items()
        }
        by_session = {sid: segs for sid, segs in by_session.items() if segs}
        if not by_session:
            continue
        project_segs = [s for segs in by_session.values() for s in segs]
        all_segments.extend(project_segs)
        active_sessions.update(by_session)
        session_hours = {sid: _hours(segs) for sid, segs in by_session.items()}

        digest: ProjectDigest | None = None
        if provider is not None:
            digest = build_project_digest(
                conn,
                provider,
                ref,
                period,
                lang=lang,
                budget_tokens=cfg.llm.budget_tokens,
                author_emails=emails,
                redact_opts=opts,
            )
            if digest is not None:
                digests.append(digest)
        sections.append(
            ProjectSection(
                ref=ref,
                hours=_hours(project_segs),
                digest=digest,
                feature_hours=_feature_hours(digest, session_hours) if digest else {},
            )
        )

        if want_appendix:
            root = _root(ref)

            def red(text: str, root: str | None = root) -> str:
                return redact_text(
                    text,
                    project_root=root,
                    extra_patterns=opts.extra_patterns,
                    redact_emails=opts.redact_emails,
                )

            for sid, segs in by_session.items():
                title = titles.get(sid)
                session_rows.append(
                    SessionRow(
                        date=min(s.start for s in segs).astimezone(tz),
                        project=ref.name,
                        title=red(title) if title else None,
                        hours=session_hours[sid],
                    )
                )
            if root is not None and emails:
                for c in gitlog.commits_in(root, period, list(emails)):
                    commit_rows.append(
                        CommitRow(c.ts.astimezone(tz), ref.name, c.sha[:7], red(c.subject))
                    )

    sections.sort(key=lambda s: (-s.hours, s.ref.name.casefold()))
    hours_by_name = {s.ref.name: s.hours for s in sections}

    summary = None
    if provider is not None and digests:
        summary = build_period_summary(
            provider, digests, period, lang, hours=hours_by_name, redact_opts=opts
        )

    research: list[ResearchRow] = []
    blockers: list[str] = []
    next_steps: list[str] = []
    for s in sections:
        if s.digest is None:
            continue
        for r in s.digest.research:
            sources = [e for e in r.evidence if e.startswith(("http://", "https://"))]
            research.append(
                ResearchRow(s.ref.name, r.topic, r.summary, r.why, r.applied_to, sources)
            )
        blockers += [f"{s.ref.name}: {b}" for b in s.digest.blockers if b.strip()]
        next_steps += [f"{s.ref.name}: {n}" for n in s.digest.next_steps if n.strip()]

    appendix = None
    if want_appendix:
        session_rows.sort(key=lambda r: (r.date, r.project))
        commit_rows.sort(key=lambda r: (r.date, r.project))
        appendix = Appendix(session_rows, commit_rows)

    earliest = repo.earliest_ingested(conn)
    # by local date: data starting at 09:00 on the period's first day is complete coverage
    data_since = (
        earliest
        if earliest is not None and earliest.astimezone(tz).date() > period.start.date()
        else None
    )

    return ReportData(
        period=period,
        lang=lang,
        author=cfg.report.author,
        generated_at=generated_at,
        summary=summary,
        totals=Totals(len(sections), len(active_sessions), _hours(all_segments)),
        projects=sections,
        techniques=_techniques(sections),
        research=research,
        blockers=blockers,
        next_steps=next_steps,
        appendix=appendix,
        data_since=data_since,
        sections=cfg.report.sections,
        llm=provider is not None,
        redact=opts,
    )


def _slug(text: str) -> str:
    s = text.replace("đ", "d").replace("Đ", "D")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii").lower()
    return _SLUG_RE.sub("-", s).strip("-")


def report_filename(period: Period, project_names: list[str] | None) -> str:
    """``worklens_<from>_<to>[_<slug of project names, <= 40 chars>].pdf`` (to inclusive)."""
    first = period.start.date()
    last = (period.end - timedelta(days=1)).date()
    name = f"worklens_{first.isoformat()}_{last.isoformat()}"
    if project_names:
        slug = _slug("-".join(project_names))[:_MAX_SLUG].strip("-")
        if slug:
            name += f"_{slug}"
    return name + ".pdf"
