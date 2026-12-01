"""Report periods (day/week/month/year/custom) computed in local wall time."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import tzlocal

Kind = Literal["day", "week", "month", "year", "custom"]
Lang = Literal["vi", "en"]

PERIOD_ARGS = (
    "today",
    "yesterday",
    "this-week",
    "last-week",
    "this-month",
    "last-month",
    "this-year",
    "last-year",
)

_EN_MONTHS = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)  # fmt: skip


def resolve_tz(name: str | None) -> ZoneInfo:
    """Return the IANA zone ``name``, or the system local zone (DST-aware) when None."""
    if name is None:
        tz = tzlocal.get_localzone()
        if isinstance(tz, ZoneInfo):
            return tz
        key = getattr(tz, "key", None) or str(tz)
        try:
            return ZoneInfo(key)
        except (ZoneInfoNotFoundError, ValueError) as e:
            raise ValueError(f"could not determine local timezone ({key!r})") from e
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError) as e:
        raise ValueError(f"unknown timezone {name!r}; use an IANA name like 'Europe/Berlin'") from e


@dataclass(frozen=True)
class Period:
    """Half-open ``[start, end)`` window of aware datetimes in the user's timezone."""

    start: datetime
    end: datetime
    kind: Kind

    def contains(self, ts: datetime) -> bool:
        """True if the instant ``ts`` (any tz) falls in ``[start, end)``."""
        t = ts.astimezone(UTC)
        return self.start.astimezone(UTC) <= t < self.end.astimezone(UTC)

    def label(self, lang: Lang = "vi") -> str:
        first = self.start.date()
        last = (self.end - timedelta(days=1)).date()
        return (
            _label_vi(self.kind, first, last) if lang == "vi" else _label_en(self.kind, first, last)
        )


def _label_vi(kind: Kind, a: date, b: date) -> str:
    if kind == "day" or (kind == "custom" and a == b):
        prefix = "Ngày " if kind == "day" else ""
        return f"{prefix}{a:%d/%m/%Y}"
    if kind == "month":
        return f"Tháng {a.month}/{a.year}"
    if kind == "year":
        return f"Năm {a.year}"
    if a.year != b.year:
        rng = f"{a:%d/%m/%Y}–{b:%d/%m/%Y}"
    elif a.month != b.month or kind == "custom":
        rng = f"{a:%d/%m}–{b:%d/%m/%Y}"
    else:
        rng = f"{a:%d}–{b:%d/%m/%Y}"
    if kind == "week":
        return f"Tuần {a.isocalendar().week} ({rng})"
    return rng


def _fmt_en(x: date, *, day: bool = True, month: bool = True, year: bool = True) -> str:
    parts = []
    if day:
        parts.append(str(x.day))
    if month:
        parts.append(_EN_MONTHS[x.month - 1][:3])
    if year:
        parts.append(str(x.year))
    return " ".join(parts)


def _label_en(kind: Kind, a: date, b: date) -> str:
    if kind == "day" or (kind == "custom" and a == b):
        return _fmt_en(a)
    if kind == "month":
        return f"{_EN_MONTHS[a.month - 1]} {a.year}"
    if kind == "year":
        return str(a.year)
    if a.year != b.year:
        rng = f"{_fmt_en(a)} – {_fmt_en(b)}"
    elif a.month != b.month:
        rng = f"{_fmt_en(a, year=False)} – {_fmt_en(b)}"
    else:
        rng = f"{a.day}–{_fmt_en(b)}"
    if kind == "week":
        return f"Week {a.isocalendar().week} ({rng})"
    return rng


def _midnight(d: date, tz: ZoneInfo) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=tz)


def _bounds(kind: Kind, today: date, offset: int) -> tuple[date, date]:
    """Local-date bounds of the period of ``kind`` containing ``today``, shifted by ``offset``."""
    if kind == "day":
        s = today + timedelta(days=offset)
        return s, s + timedelta(days=1)
    if kind == "week":
        s = today - timedelta(days=today.weekday()) + timedelta(weeks=offset)
        return s, s + timedelta(days=7)
    if kind == "month":
        idx = today.year * 12 + today.month - 1 + offset
        ny, nm = divmod(idx + 1, 12)
        y, mo = divmod(idx, 12)
        return date(y, mo + 1, 1), date(ny, nm + 1, 1)
    if kind == "year":
        return date(today.year + offset, 1, 1), date(today.year + offset + 1, 1, 1)
    raise ValueError(f"unknown period kind {kind!r}; expected day, week, month or year")


def _check_kind(kind: str) -> Kind:
    for k in ("day", "week", "month", "year"):
        if kind == k:
            return k
    raise ValueError(f"unknown period kind {kind!r}; expected day, week, month or year")


def _period(kind: Kind, today: date, offset: int, tz: ZoneInfo) -> Period:
    s, e = _bounds(kind, today, offset)
    return Period(_midnight(s, tz), _midnight(e, tz), kind)


def last_complete_period(kind: str, now: datetime, tz: ZoneInfo) -> Period:
    """The most recent complete period of ``kind`` before ``now`` (local wall time)."""
    return _period(_check_kind(kind), now.astimezone(tz).date(), -1, tz)


def periods_between(kind: str, since: datetime, now: datetime, tz: ZoneInfo) -> list[Period]:
    """All complete periods whose end is in ``(since, now]``, oldest first."""
    since_l, now_l = since.astimezone(tz), now.astimezone(tz)
    k = _check_kind(kind)
    p = _period(k, now_l.date(), 0, tz)
    offset = 0 if p.end <= now_l else -1
    out: list[Period] = []
    while True:
        p = _period(k, now_l.date(), offset, tz)
        if p.end <= since_l:
            break
        out.append(p)
        offset -= 1
    out.reverse()
    return out


def parse_period_arg(arg: str, now: datetime, tz: ZoneInfo) -> Period:
    """Parse a CLI period name (see ``PERIOD_ARGS``); ``this-*`` end at their natural end."""
    today = now.astimezone(tz).date()
    table: dict[str, tuple[Kind, int]] = {
        "today": ("day", 0),
        "yesterday": ("day", -1),
        "this-week": ("week", 0),
        "last-week": ("week", -1),
        "this-month": ("month", 0),
        "last-month": ("month", -1),
        "this-year": ("year", 0),
        "last-year": ("year", -1),
    }
    if arg not in table:
        raise ValueError(f"unknown period {arg!r}; valid: {', '.join(PERIOD_ARGS)}")
    kind, offset = table[arg]
    return _period(kind, today, offset, tz)


def custom_period(from_date: date, to_date: date, tz: ZoneInfo) -> Period:
    """Custom period from ``from_date`` to ``to_date`` inclusive (end = to_date + 1 day)."""
    if to_date < from_date:
        raise ValueError("period end date is before start date")
    return Period(_midnight(from_date, tz), _midnight(to_date + timedelta(days=1), tz), "custom")
