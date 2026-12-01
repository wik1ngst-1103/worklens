from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from worklens.periods import (
    Period,
    custom_period,
    last_complete_period,
    parse_period_arg,
    periods_between,
    resolve_tz,
)

HCM = ZoneInfo("Asia/Ho_Chi_Minh")
BER = ZoneInfo("Europe/Berlin")


def d(y: int, m: int, day: int, tz: ZoneInfo = HCM, h: int = 0, mi: int = 0) -> datetime:
    return datetime(y, m, day, h, mi, tzinfo=tz)


def test_last_week_monday_boundary() -> None:
    p = last_complete_period("week", d(2026, 11, 30, h=8, mi=30), HCM)
    assert (p.start, p.end, p.kind) == (d(2026, 11, 23), d(2026, 11, 30), "week")


def test_last_week_midweek() -> None:
    p = last_complete_period("week", d(2026, 12, 2, h=9), HCM)
    assert (p.start, p.end) == (d(2026, 11, 23), d(2026, 11, 30))


def test_last_day() -> None:
    p = last_complete_period("day", d(2026, 12, 1, h=3), HCM)
    assert (p.start, p.end) == (d(2026, 11, 30), d(2026, 12, 1))


def test_last_month_january() -> None:
    p = last_complete_period("month", d(2026, 1, 5), HCM)
    assert (p.start, p.end) == (d(2025, 12, 1), d(2026, 1, 1))


def test_last_year() -> None:
    p = last_complete_period("year", d(2026, 6, 1), HCM)
    assert (p.start, p.end) == (d(2025, 1, 1), d(2026, 1, 1))


def test_now_in_utc_is_converted_to_tz() -> None:
    # 2026-11-29 20:00 UTC == 2026-11-30 03:00 in HCM (Monday)
    now = datetime(2026, 11, 29, 20, 0, tzinfo=UTC)
    p = last_complete_period("week", now, HCM)
    assert p.end == d(2026, 11, 30)


def test_unknown_kind() -> None:
    with pytest.raises(ValueError):
        last_complete_period("decade", d(2026, 1, 1), HCM)


def test_periods_between_three_missed_weeks() -> None:
    ps = periods_between("week", d(2026, 11, 9, h=8), d(2026, 11, 30, h=8, mi=30), HCM)
    assert len(ps) == 3
    assert [p.start for p in ps] == sorted(p.start for p in ps)
    assert ps[0].end == d(2026, 11, 16)
    assert ps[-1].end == d(2026, 11, 30)


def test_periods_between_end_exclusive_of_since_inclusive_of_now() -> None:
    since = d(2026, 11, 23)
    now = d(2026, 11, 30)
    ps = periods_between("week", since, now, HCM)
    assert [p.end for p in ps] == [d(2026, 11, 30)]


def test_periods_between_empty() -> None:
    assert periods_between("week", d(2026, 11, 30, h=9), d(2026, 12, 1), HCM) == []


def test_dst_week_europe_berlin() -> None:
    p = last_complete_period("week", d(2026, 3, 30, BER, h=8), BER)
    assert p.start == d(2026, 3, 23, BER)
    assert p.end == d(2026, 3, 30, BER)
    assert p.end.astimezone(UTC) - p.start.astimezone(UTC) == timedelta(hours=167)


def test_dst_autumn_week_is_169h() -> None:
    p = last_complete_period("week", d(2026, 10, 26, BER, h=8), BER)
    utc = UTC
    assert p.end.astimezone(utc) - p.start.astimezone(utc) == timedelta(hours=169)


def test_parse_period_args() -> None:
    now = d(2026, 12, 2, h=10)  # Wednesday
    assert parse_period_arg("today", now, HCM).start == d(2026, 12, 2)
    assert parse_period_arg("yesterday", now, HCM).start == d(2026, 12, 1)
    tw = parse_period_arg("this-week", now, HCM)
    assert (tw.start, tw.end) == (d(2026, 11, 30), d(2026, 12, 7))
    assert parse_period_arg("last-week", now, HCM).start == d(2026, 11, 23)
    tm = parse_period_arg("this-month", now, HCM)
    assert (tm.start, tm.end) == (d(2026, 12, 1), d(2027, 1, 1))
    assert parse_period_arg("last-month", now, HCM).start == d(2026, 11, 1)
    ty = parse_period_arg("this-year", now, HCM)
    assert (ty.start, ty.end) == (d(2026, 1, 1), d(2027, 1, 1))
    assert parse_period_arg("last-year", now, HCM).start == d(2025, 1, 1)


def test_parse_period_arg_unknown_lists_valid() -> None:
    with pytest.raises(ValueError, match="last-week"):
        parse_period_arg("next-week", d(2026, 12, 2), HCM)


def test_custom_period_inclusive_end() -> None:
    p = custom_period(date(2026, 11, 1), date(2026, 11, 15), HCM)
    assert (p.start, p.end, p.kind) == (d(2026, 11, 1), d(2026, 11, 16), "custom")


def test_custom_period_invalid_range() -> None:
    with pytest.raises(ValueError):
        custom_period(date(2026, 11, 15), date(2026, 11, 1), HCM)


def test_resolve_tz() -> None:
    assert resolve_tz("Europe/Berlin") == BER
    assert isinstance(resolve_tz(None), ZoneInfo)
    with pytest.raises(ValueError, match="Not/AZone"):
        resolve_tz("Not/AZone")


def make(kind: str, start: datetime, end: datetime) -> Period:
    return Period(start=start, end=end, kind=kind)  # type: ignore[arg-type]


def test_label_vi_week() -> None:
    assert make("week", d(2026, 11, 23), d(2026, 11, 30)).label("vi") == "Tuần 48 (23–29/11/2026)"
    p = last_complete_period("week", d(2026, 12, 1), HCM)
    assert p.label("vi") == "Tuần 48 (23–29/11/2026)"


def test_label_vi_week_exact_spec_example() -> None:
    # ISO week 48 of 2026 starts Mon 23/11; the spec example range 24–30 is a Tue–Mon
    # window, so build it directly to check the formatting.
    assert make("week", d(2026, 11, 24), d(2026, 12, 1)).label("vi") == "Tuần 48 (24–30/11/2026)"


def test_label_vi_variants() -> None:
    assert make("week", d(2026, 11, 30), d(2026, 12, 7)).label("vi") == "Tuần 49 (30/11–06/12/2026)"
    assert (
        make("week", d(2025, 12, 29), d(2026, 1, 5)).label("vi") == "Tuần 1 (29/12/2025–04/01/2026)"
    )
    assert make("day", d(2026, 11, 30), d(2026, 12, 1)).label("vi") == "Ngày 30/11/2026"
    assert make("month", d(2026, 11, 1), d(2026, 12, 1)).label("vi") == "Tháng 11/2026"
    assert make("year", d(2025, 1, 1), d(2026, 1, 1)).label("vi") == "Năm 2025"
    assert make("custom", d(2026, 11, 1), d(2026, 11, 16)).label("vi") == "01/11–15/11/2026"
    assert make("custom", d(2025, 12, 15), d(2026, 1, 11)).label("vi") == "15/12/2025–10/01/2026"
    assert make("custom", d(2026, 11, 30), d(2026, 12, 1)).label("vi") == "30/11/2026"


def test_label_en_variants() -> None:
    assert make("day", d(2026, 11, 30), d(2026, 12, 1)).label("en") == "30 Nov 2026"
    assert make("week", d(2026, 11, 24), d(2026, 12, 1)).label("en") == "Week 48 (24–30 Nov 2026)"
    assert (
        make("week", d(2026, 11, 30), d(2026, 12, 7)).label("en") == "Week 49 (30 Nov – 6 Dec 2026)"
    )
    assert (
        make("week", d(2025, 12, 29), d(2026, 1, 5)).label("en")
        == "Week 1 (29 Dec 2025 – 4 Jan 2026)"
    )
    assert make("month", d(2026, 11, 1), d(2026, 12, 1)).label("en") == "November 2026"
    assert make("year", d(2025, 1, 1), d(2026, 1, 1)).label("en") == "2025"
    assert make("custom", d(2026, 11, 1), d(2026, 11, 16)).label("en") == "1–15 Nov 2026"
    assert (
        make("custom", d(2025, 12, 15), d(2026, 1, 11)).label("en") == "15 Dec 2025 – 10 Jan 2026"
    )
    assert make("custom", d(2026, 10, 30), d(2026, 11, 16)).label("en") == "30 Oct – 15 Nov 2026"


def utc(y: int, m: int, day: int, h: int, mi: int) -> datetime:
    return datetime(y, m, day, h, mi, tzinfo=UTC)


def test_event_belongs_to_local_period_in_ho_chi_minh() -> None:
    ev = utc(2026, 11, 29, 18, 30)  # 2026-11-30 01:30 local (Monday), still 29/11 in UTC
    now = d(2026, 12, 2, h=9)
    assert parse_period_arg("yesterday", d(2026, 12, 1, h=9), HCM).contains(ev)
    assert parse_period_arg("this-week", now, HCM).contains(ev)
    assert not parse_period_arg("last-week", now, HCM).contains(ev)
    nov = d(2026, 11, 30, h=9)
    assert parse_period_arg("this-month", nov, HCM).contains(ev)
    assert not parse_period_arg("last-month", nov, HCM).contains(ev)
    # 2026-10-31 17:30Z is 01/11 00:30 local: November, not October
    oct_end = utc(2026, 10, 31, 17, 30)
    assert parse_period_arg("this-month", nov, HCM).contains(oct_end)
    assert not parse_period_arg("last-month", nov, HCM).contains(oct_end)


def test_event_on_year_boundary_berlin() -> None:
    now = d(2026, 6, 15, BER, h=12)
    before = datetime(2025, 12, 31, 23, 30, tzinfo=BER)  # 22:30Z
    after = datetime(2026, 1, 1, 0, 30, tzinfo=BER)  # 23:30Z on 31 Dec
    assert before.astimezone(UTC).year == 2025 == after.astimezone(UTC).year
    ly = parse_period_arg("last-year", now, BER)
    ty = parse_period_arg("this-year", now, BER)
    assert ly.contains(before) and not ly.contains(after)
    assert ty.contains(after) and not ty.contains(before)
    dec = last_complete_period("month", d(2026, 1, 5, BER), BER)
    jan = parse_period_arg("this-month", d(2026, 1, 5, BER), BER)
    assert dec.contains(before) and not dec.contains(after)
    assert jan.contains(after) and not jan.contains(before)


def test_event_on_berlin_dst_day_belongs_to_correct_day() -> None:
    sat = parse_period_arg("yesterday", d(2026, 3, 29, BER, h=9), BER)
    sun = parse_period_arg("today", d(2026, 3, 29, BER, h=9), BER)
    ev = datetime(2026, 3, 28, 22, 59, tzinfo=UTC)  # 23:59 CET Saturday
    ev2 = datetime(2026, 3, 28, 23, 0, tzinfo=UTC)  # 00:00 Sunday local
    assert sat.contains(ev) and not sun.contains(ev)
    assert sun.contains(ev2) and not sat.contains(ev2)


def test_invalid_kind_rejected() -> None:
    with pytest.raises(ValueError):
        periods_between("custom", d(2026, 1, 1), d(2026, 2, 1), HCM)
