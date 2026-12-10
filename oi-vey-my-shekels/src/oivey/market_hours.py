"""When TASE and the US market are open, so the watcher can stay silent the rest of the time.

TASE (since 5 Jan 2026 it trades Monday-Friday, Israel time):
  Mon-Thu 09:59-17:25 (closing auction ends 17:25), Fri 09:59-13:50.
  Source: MSCI notice "Change of Israel Trading Schedule - Effective January 5th, 2026"
  and the Israel Securities Authority's trading-days guide.
US (NYSE/Nasdaq, New York time): Mon-Fri 09:30-16:00, 13:00 on early-close days.
  Holidays follow NYSE's published rules (computed below).

TASE holidays follow the Hebrew calendar and the public lists disagree with each other, so we
don't hardcode them. Instead the watcher confirms a market really traded today by checking that
its index (TA-125 / S&P 500) has a bar dated today - see watcher.market_traded_today.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from zoneinfo import ZoneInfo

TZ_IL = ZoneInfo("Asia/Jerusalem")
TZ_NY = ZoneInfo("America/New_York")

# Free quotes are ~15-20 min late, so the last moves of the day arrive after the bell.
DELAY_GRACE = dt.timedelta(minutes=20)

MARKETS = ("TASE", "US")
INDEX = {"TASE": "^TA125.TA", "US": "^GSPC"}
TZ = {"TASE": TZ_IL, "US": TZ_NY}


@dataclass(frozen=True)
class Session:
    market: str
    day: dt.date  # local exchange date
    open: dt.datetime  # aware
    close: dt.datetime  # aware


def market_of(ticker: str) -> str | None:
    """'TASE' for .TA, 'US' for plain symbols (Yahoo writes share classes as BRK-B),
    None for indexes and other exchanges (.L, .TO...), which the watcher doesn't cover."""
    t = ticker.upper()
    if t.endswith(".TA"):
        return "TASE"
    if t.startswith("^") or "=" in t or "." in t:
        return None
    return "US"


# ---------------------------------------------------------------- US rules
def _easter(year: int) -> dt.date:
    """Gregorian Easter (Anonymous Gregorian algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = (h + l - 7 * m + 114) % 31 + 1
    return dt.date(year, month, day)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> dt.date:
    d = dt.date(year, month, 1)
    d += dt.timedelta(days=(weekday - d.weekday()) % 7)
    return d + dt.timedelta(weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> dt.date:
    d = dt.date(year + (month == 12), month % 12 + 1, 1) - dt.timedelta(days=1)
    return d - dt.timedelta(days=(d.weekday() - weekday) % 7)


def _observed(d: dt.date) -> dt.date | None:
    """Saturday holiday -> Friday, Sunday -> Monday."""
    if d.weekday() == 5:
        return d - dt.timedelta(days=1)
    if d.weekday() == 6:
        return d + dt.timedelta(days=1)
    return d


def us_holidays(year: int) -> set[dt.date]:
    days = {
        _nth_weekday(year, 1, 0, 3),   # Martin Luther King Jr. Day
        _nth_weekday(year, 2, 0, 3),   # Washington's Birthday
        _easter(year) - dt.timedelta(days=2),  # Good Friday
        _last_weekday(year, 5, 0),     # Memorial Day
        _observed(dt.date(year, 6, 19)),  # Juneteenth
        _observed(dt.date(year, 7, 4)),   # Independence Day
        _nth_weekday(year, 9, 0, 1),   # Labor Day
        _nth_weekday(year, 11, 3, 4),  # Thanksgiving
        _observed(dt.date(year, 12, 25)),  # Christmas
    }
    new_year = dt.date(year, 1, 1)
    if new_year.weekday() == 6:
        days.add(new_year + dt.timedelta(days=1))
    elif new_year.weekday() < 5:
        days.add(new_year)
    # NYSE does not close on Friday Dec 31 when Jan 1 falls on a Saturday.
    return {d for d in days if d.year == year}


def us_early_closes(year: int) -> set[dt.date]:
    out = {_nth_weekday(year, 11, 3, 4) + dt.timedelta(days=1)}  # day after Thanksgiving
    jul3, dec24 = dt.date(year, 7, 3), dt.date(year, 12, 24)
    hol = us_holidays(year)
    for d in (jul3, dec24):
        if d.weekday() < 5 and d not in hol:
            out.add(d)
    return out


# ---------------------------------------------------------------- sessions
def session_on(market: str, day: dt.date) -> Session | None:
    """Regular session for a local exchange date, or None if it is a weekend/known holiday."""
    if day.weekday() >= 5:
        return None
    tz = TZ[market]
    if market == "TASE":
        close = dt.time(13, 50) if day.weekday() == 4 else dt.time(17, 25)
        return Session(market, day, dt.datetime.combine(day, dt.time(9, 59), tz), dt.datetime.combine(day, close, tz))
    if market == "US":
        if day in us_holidays(day.year):
            return None
        close = dt.time(13, 0) if day in us_early_closes(day.year) else dt.time(16, 0)
        return Session(market, day, dt.datetime.combine(day, dt.time(9, 30), tz), dt.datetime.combine(day, close, tz))
    raise ValueError(f"unknown market {market!r}")


def local_today(market: str, now: dt.datetime) -> dt.date:
    return now.astimezone(TZ[market]).date()


def todays_session(market: str, now: dt.datetime) -> Session | None:
    return session_on(market, local_today(market, now))


def is_open(market: str, now: dt.datetime, grace: dt.timedelta = DELAY_GRACE) -> bool:
    """Inside today's session, plus `grace` after the bell because the data is delayed."""
    s = todays_session(market, now)
    return s is not None and s.open <= now <= s.close + grace


def open_markets(now: dt.datetime) -> list[str]:
    return [m for m in MARKETS if is_open(m, now)]


def next_session_day(market: str, day: dt.date) -> dt.date:
    d = day + dt.timedelta(days=1)
    while session_on(market, d) is None:
        d += dt.timedelta(days=1)
    return d


def status_line(now: dt.datetime) -> str:
    parts = []
    for m in MARKETS:
        s = todays_session(m, now)
        if s is None:
            parts.append(f"{m} closed today")
        elif now < s.open:
            parts.append(f"{m} opens {s.open:%H:%M} {s.open.tzname()}")
        elif now <= s.close:
            parts.append(f"{m} OPEN until {s.close:%H:%M} {s.close.tzname()}")
        elif now <= s.close + DELAY_GRACE:
            parts.append(f"{m} closed {s.close:%H:%M} (catching delayed data)")
        else:
            parts.append(f"{m} closed {s.close:%H:%M} {s.close.tzname()}")
    return " · ".join(parts)
