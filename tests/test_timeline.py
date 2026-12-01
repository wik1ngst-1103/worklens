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


def test_total_minutes_across_berlin_dst_jump() -> None:
    ber = ZoneInfo("Europe/Berlin")
    # 01:30 CET -> 03:30 CEST on 2026-03-29 is 1h elapsed, not 2h wall-clock
    seg = Segment(
        datetime(2026, 3, 29, 1, 30, tzinfo=ber), datetime(2026, 3, 29, 3, 30, tzinfo=ber)
    )
    assert total_minutes([seg]) == 60
    # also across the autumn repeat: 01:30 CEST -> 03:30 CET (2026-10-25) is 3h
    seg2 = Segment(
        datetime(2026, 10, 25, 1, 30, tzinfo=ber), datetime(2026, 10, 25, 3, 30, tzinfo=ber)
    )
    assert total_minutes([seg2]) == 180


def test_segments_and_merge_with_local_berlin_timestamps_over_dst() -> None:
    ber = ZoneInfo("Europe/Berlin")
    ts = [datetime(2026, 3, 29, 1, 50, tzinfo=ber), datetime(2026, 3, 29, 3, 5, tzinfo=ber)]
    # true gap is 15 min (not 75): a single segment
    segs = segments_from_timestamps(ts)
    assert len(segs) == 1
    assert total_minutes(merge_segments(segs)) == 15 + 2


def test_clip_straddling_berlin_dst_night_into_day_periods() -> None:
    ber = ZoneInfo("Europe/Berlin")
    sat = Period(datetime(2026, 3, 28, tzinfo=ber), datetime(2026, 3, 29, tzinfo=ber), "day")
    sun = Period(datetime(2026, 3, 29, tzinfo=ber), datetime(2026, 3, 30, tzinfo=ber), "day")
    assert sun.end.astimezone(UTC) - sun.start.astimezone(UTC) == timedelta(hours=23)
    seg = Segment(datetime(2026, 3, 28, 23, 0, tzinfo=ber), datetime(2026, 3, 29, 4, 0, tzinfo=ber))
    # 23:00 CET -> 04:00 CEST = 4h elapsed: 60 min on Saturday, 3h on Sunday
    assert total_minutes(clip([seg], sat)) == 60
    assert total_minutes(clip([seg], sun)) == 180


def test_tail_on_berlin_fall_back_night() -> None:
    ber = ZoneInfo("Europe/Berlin")
    # 02:59 CEST (fold=0) + 2 min tail is 2 elapsed minutes, not 62
    segs = segments_from_timestamps([datetime(2026, 10, 25, 2, 59, tzinfo=ber)], tail_min=2)
    assert total_minutes(segs) == 2


def test_gap_across_berlin_fall_back_hour() -> None:
    ber = ZoneInfo("Europe/Berlin")
    # 02:50 CEST (00:50Z) -> 02:05 CET (01:05Z, fold=1) are 15 min apart: one segment
    a = datetime(2026, 10, 25, 2, 50, tzinfo=ber)
    b = datetime(2026, 10, 25, 2, 5, fold=1, tzinfo=ber)
    assert total_minutes(segments_from_timestamps([a, b])) == 15 + 2
    # 02:05 CEST (00:05Z) -> 02:50 CET (01:50Z, fold=1) are 105 min apart: split
    c = datetime(2026, 10, 25, 2, 5, tzinfo=ber)
    d = datetime(2026, 10, 25, 2, 50, fold=1, tzinfo=ber)
    segs = segments_from_timestamps([c, d])
    assert len(segs) == 2 and total_minutes(segs) == 4
