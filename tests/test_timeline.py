from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from worklens.periods import Period
from worklens.timeline import (
    Segment,
    clip,
    merge_segments,
    round_half_hour,
    segments_from_timestamps,
    total_minutes,
)

T0 = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)


def m(n: float) -> datetime:
    return T0 + timedelta(minutes=n)


def test_segments_gap_split() -> None:
    segs = segments_from_timestamps([m(0), m(5), m(10), m(40)])
    assert len(segs) == 2
    assert segs[0] == Segment(m(0), m(12))
    assert segs[1] == Segment(m(40), m(42))
    assert total_minutes(segs) == 14


def test_segments_unsorted_and_boundary_gap() -> None:
    segs = segments_from_timestamps([m(15), m(0)])  # gap == 15 is not > 15
    assert segs == [Segment(m(0), m(17))]


def test_segments_empty_and_single() -> None:
    assert segments_from_timestamps([]) == []
    assert segments_from_timestamps([m(3)]) == [Segment(m(3), m(5))]
    assert total_minutes([]) == 0.0


def test_merge_overlapping_parallel_sessions() -> None:
    a = Segment(m(0), m(60))
    b = Segment(m(30), m(90))
    merged = merge_segments([b, a])
    assert merged == [Segment(m(0), m(90))]
    assert total_minutes(merged) == 90


def test_merge_touching_and_disjoint_and_empty() -> None:
    merged = merge_segments([Segment(m(0), m(10)), Segment(m(10), m(20)), Segment(m(30), m(40))])
    assert merged == [Segment(m(0), m(20)), Segment(m(30), m(40))]
    assert merge_segments([]) == []


def test_clip_to_period() -> None:
    tz = ZoneInfo("Asia/Ho_Chi_Minh")
    period = Period(
        start=datetime(2026, 11, 30, 18, 0, tzinfo=UTC),
        end=datetime(2026, 12, 1, 18, 0, tzinfo=UTC),
        kind="day",
    )
    day_start = datetime(2026, 11, 30, 17, 50, tzinfo=UTC)
    segs = [
        Segment(day_start, day_start + timedelta(minutes=30)),  # straddles start
        Segment(period.end - timedelta(minutes=5), period.end + timedelta(minutes=5)),
        Segment(period.end, period.end + timedelta(minutes=5)),  # fully outside
        Segment(period.start - timedelta(hours=2), period.start - timedelta(hours=1)),
    ]
    out = clip(segs, period)
    assert out == [
        Segment(period.start, day_start + timedelta(minutes=30)),
        Segment(period.end - timedelta(minutes=5), period.end),
    ]
    assert total_minutes(out) == 20 + 5
    # aware datetimes in other tz compare fine
    assert period.start.astimezone(tz).hour == 1


def test_round_half_hour() -> None:
    assert round_half_hour(44) == 0.5
    assert round_half_hour(46) == 1.0
    assert round_half_hour(0) == 0.0
    assert round_half_hour(14) == 0.0
    assert round_half_hour(15) == 0.5  # exactly 0.25h: half-up, not banker's
    assert round_half_hour(45) == 1.0  # exactly 0.75h: half-up
    assert round_half_hour(75) == 1.5
    assert round_half_hour(135) == 2.5  # 2.25h -> 2.5 (banker's would give 2.0)
