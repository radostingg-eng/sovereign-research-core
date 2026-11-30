"""US equity (NYSE) full-day trading calendar from the published rules.

No network and no third-party calendar package. The standing NYSE holiday
rules are encoded below; unscheduled full-day closures cannot be derived
from rules and are listed explicitly. Early closes are trading days. Valid
from 2004 onward (the oldest listed closure).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

NEW_YORK = ZoneInfo("America/New_York")
CALENDAR_ID = "nyse_rules_v1"
UNSCHEDULED_CLOSURES = frozenset({
    date(2004, 6, 11),
    date(2007, 1, 2),
    date(2012, 10, 29),
    date(2012, 10, 30),
    date(2018, 12, 5),
    date(2025, 1, 9),
})


def _easter_sunday(year: int) -> date:
    # Anonymous Gregorian algorithm (Meeus/Jones/Butcher).
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7 + 7 * (n - 1)
    return first + timedelta(days=offset)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    following = date(year + month // 12, month % 12 + 1, 1)
    last = following - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _observed(day: date) -> date:
    if day.weekday() == 5:
        return day - timedelta(days=1)
    if day.weekday() == 6:
        return day + timedelta(days=1)
    return day


@lru_cache(maxsize=64)
def nyse_holidays(year: int) -> frozenset[date]:
    """Rule-based NYSE full-day holidays of one calendar year."""
    new_year = date(year, 1, 1)
    days = {
        _nth_weekday(year, 1, 0, 3),
        _nth_weekday(year, 2, 0, 3),
        _easter_sunday(year) - timedelta(days=2),
        _last_weekday(year, 5, 0),
        _observed(date(year, 7, 4)),
        _nth_weekday(year, 9, 0, 1),
        _nth_weekday(year, 11, 3, 4),
        _observed(date(year, 12, 25)),
    }
    # A Saturday New Year's Day is not observed on the prior Friday (NYSE
    # keeps the last trading day of the year open).
    if new_year.weekday() != 5:
        days.add(_observed(new_year))
    if year >= 2022:
        days.add(_observed(date(year, 6, 19)))
    return frozenset(days)


def is_trading_day(day: date) -> bool:
    return (
        day.weekday() < 5
        and day not in nyse_holidays(day.year)
        and day not in UNSCHEDULED_CLOSURES
    )


def session_date(instant: datetime) -> date:
    """The New York date of an aware instant, rolled forward to the next
    trading day when that date is a weekend or a closure."""
    day = instant.astimezone(NEW_YORK).date()
    while not is_trading_day(day):
        day += timedelta(days=1)
    return day


def trading_days_after(start: date, end: date, *, cap: int) -> int:
    """Trading days in (start, end], counted up to cap + 1 and no further,
    so a far-apart pair costs a few steps rather than the whole span."""
    count = 0
    day = start
    while day < end and count <= cap:
        day += timedelta(days=1)
        if is_trading_day(day):
            count += 1
    return count
