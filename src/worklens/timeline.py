"""Active-time estimation: turn event timestamps into merged work segments."""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from worklens.periods import Period


@dataclass(frozen=True)
class Segment:
    """A span of active work, half-open ``[start, end)``; both datetimes are aware."""

    start: datetime
    end: datetime


def segments_from_timestamps(
    ts: Sequence[datetime], idle_gap_min: int = 15, tail_min: int = 2
) -> list[Segment]:
    """Group timestamps into segments, splitting where the gap exceeds ``idle_gap_min``.

    Each segment spans ``[first, last + tail_min]``; a single event yields only the tail.
    """
    if not ts:
        return []
    ordered = sorted(_utc(t) for t in ts)  # tail/gap math on instants, not wall time
    gap = timedelta(minutes=idle_gap_min)
    tail = timedelta(minutes=tail_min)
    segs: list[Segment] = []
    first = prev = ordered[0]
    for t in ordered[1:]:
        if t - prev > gap:
            segs.append(Segment(first, prev + tail))
            first = t
        prev = t
    segs.append(Segment(first, prev + tail))
    return segs


def _utc(dt: datetime) -> datetime:
    # Aware datetimes sharing one tzinfo compare/subtract as naive wall time, which is wrong
    # across DST jumps; always do arithmetic on UTC instants.
    return dt.astimezone(UTC)


def merge_segments(segs: Iterable[Segment]) -> list[Segment]:
    """Merge overlapping or touching segments (sorted by start, compared as UTC instants)."""
    out: list[Segment] = []
    for s in sorted(segs, key=lambda x: (_utc(x.start), _utc(x.end))):
        if out and _utc(s.start) <= _utc(out[-1].end):
            if _utc(s.end) > _utc(out[-1].end):
                out[-1] = Segment(out[-1].start, s.end)
        else:
            out.append(s)
    return out


def total_minutes(segs: Iterable[Segment]) -> float:
    """Sum of true elapsed minutes (does not merge; call ``merge_segments`` first)."""
    return sum((_utc(s.end) - _utc(s.start)).total_seconds() for s in segs) / 60.0


def clip(segs: Iterable[Segment], period: Period) -> list[Segment]:
    """Intersect segments with ``[period.start, period.end)``, dropping empty results."""
    out: list[Segment] = []
    for s in segs:
        start = s.start if _utc(s.start) >= _utc(period.start) else period.start
        end = s.end if _utc(s.end) <= _utc(period.end) else period.end
        if _utc(start) < _utc(end):
            out.append(Segment(start, end))
    return out


def round_half_hour(minutes: float) -> float:
    """Convert minutes to hours rounded to the nearest 0.5 h.

    Ties round half up (0.25 h -> 0.5, 0.75 h -> 1.0), not banker's rounding.
    """
    return math.floor(minutes / 60.0 * 2 + 0.5) / 2
