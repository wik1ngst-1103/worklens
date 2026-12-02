"""Report data model: everything the PDF renderer needs, already aggregated.

Hours are kept as unrounded floats (hours); rounding to 0.5 h happens only at display time.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from worklens.config import ReportSections
from worklens.digest.pipeline import RedactOpts
from worklens.digest.schema import PeriodSummary, ProjectDigest
from worklens.periods import Lang, Period
from worklens.projects import ProjectRef

__all__ = [
    "Appendix",
    "CommitRow",
    "ProjectSection",
    "ReportData",
    "ReportSections",
    "ResearchRow",
    "SessionRow",
    "TechniqueRow",
    "Totals",
]


@dataclass(frozen=True)
class Totals:
    projects: int
    sessions: int
    hours: float


@dataclass(frozen=True)
class ProjectSection:
    """One project. ``ref.id`` is a root path: it is never rendered (only ``ref.name``)."""

    ref: ProjectRef
    hours: float
    digest: ProjectDigest | None
    feature_hours: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class TechniqueRow:
    name: str
    where: list[str]
    purpose: str


@dataclass(frozen=True)
class ResearchRow:
    project: str
    topic: str
    summary: str = ""
    why: str = ""
    applied_to: str = ""
    sources: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class SessionRow:
    date: datetime  # local time of the first activity inside the period
    project: str
    title: str | None
    hours: float


@dataclass(frozen=True)
class CommitRow:
    date: datetime
    project: str
    sha: str  # short
    subject: str


@dataclass(frozen=True)
class Appendix:
    sessions: list[SessionRow]
    commits: list[CommitRow]


@dataclass(frozen=True)
class ReportData:
    period: Period
    lang: Lang
    author: str
    generated_at: datetime
    summary: PeriodSummary | None
    totals: Totals
    projects: list[ProjectSection]
    techniques: list[TechniqueRow]
    research: list[ResearchRow]
    blockers: list[str]
    next_steps: list[str]
    appendix: Appendix | None
    data_since: datetime | None
    sections: ReportSections
    llm: bool = True  # False for --no-llm reports (no digests / summary by design)
    redact: RedactOpts = field(default_factory=RedactOpts)
