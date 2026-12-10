import datetime as dt

import pytest

from oivey import market_hours as mh
from oivey.watcher import summary_due

IL, NY = mh.TZ_IL, mh.TZ_NY


def il(y, mo, d, h, mi=0):
    return dt.datetime(y, mo, d, h, mi, tzinfo=IL)


def ny(y, mo, d, h, mi=0):
    return dt.datetime(y, mo, d, h, mi, tzinfo=NY)


def test_market_of():
    assert mh.market_of("teva.ta") == "TASE"
    assert mh.market_of("AAPL") == "US" and mh.market_of("BRK-B") == "US"
    assert mh.market_of("VOD.L") is None and mh.market_of("^GSPC") is None and mh.market_of("USDILS=X") is None


@pytest.mark.parametrize("when,open_", [
    (il(2026, 12, 10, 9, 58), False),   # Thu before the open
    (il(2026, 12, 10, 9, 59), True),
    (il(2026, 12, 10, 17, 25), True),   # closing auction end
    (il(2026, 12, 10, 17, 45), True),   # +20 min: delayed data still arriving
    (il(2026, 12, 10, 17, 46), False),
    (il(2026, 12, 11, 13, 50), True),   # Friday short day
    (il(2026, 12, 11, 14, 11), False),
    (il(2026, 12, 12, 12, 0), False),   # Saturday
    (il(2026, 12, 13, 12, 0), False),   # Sunday - TASE no longer trades Sundays (since Jan 2026)
    (il(2026, 12, 14, 12, 0), True),    # Monday
])
def test_tase_hours(when, open_):
    assert mh.is_open("TASE", when) is open_


def test_us_hours_follow_new_york_time():
    assert not mh.is_open("US", ny(2026, 12, 10, 9, 29))
    assert mh.is_open("US", ny(2026, 12, 10, 9, 30))
    assert mh.is_open("US", ny(2026, 12, 10, 16, 20)) and not mh.is_open("US", ny(2026, 12, 10, 16, 21))
    # March 2026: US already on summer time, Israel not yet - 09:30 New York = 15:30 Israel that week
    assert mh.is_open("US", il(2026, 3, 16, 15, 30)) and not mh.is_open("US", il(2026, 3, 16, 15, 29))


def test_nyse_holidays_match_published_calendar():
    assert mh.us_holidays(2026) == {
        dt.date(2026, 1, 1), dt.date(2026, 1, 19), dt.date(2026, 2, 16), dt.date(2026, 4, 3),
        dt.date(2026, 5, 25), dt.date(2026, 6, 19), dt.date(2026, 7, 3), dt.date(2026, 9, 7),
        dt.date(2026, 11, 26), dt.date(2026, 12, 25),
    }
    assert mh.us_holidays(2027) == {
        dt.date(2027, 1, 1), dt.date(2027, 1, 18), dt.date(2027, 2, 15), dt.date(2027, 3, 26),
        dt.date(2027, 5, 31), dt.date(2027, 6, 18), dt.date(2027, 7, 5), dt.date(2027, 9, 6),
        dt.date(2027, 11, 25), dt.date(2027, 12, 24),
    }
    # Jan 1 2028 is a Saturday: NYSE does NOT close Friday Dec 31 2027
    assert dt.date(2027, 12, 31) not in mh.us_holidays(2027)
    assert mh.us_early_closes(2026) == {dt.date(2026, 11, 27), dt.date(2026, 12, 24)}
    s = mh.session_on("US", dt.date(2026, 11, 27))
    assert s.close.hour == 13


def test_next_session_day():
    assert mh.next_session_day("TASE", dt.date(2026, 12, 10)) == dt.date(2026, 12, 11)  # Thu -> Fri
    assert mh.next_session_day("US", dt.date(2026, 12, 11)) == dt.date(2026, 12, 14)    # Fri -> Mon
    assert mh.next_session_day("US", dt.date(2026, 11, 25)) == dt.date(2026, 11, 27)    # skips Thanksgiving


def test_summary_timing():
    # Thursday: TASE closes 17:25, US 23:00 Israel time -> summary after the US close
    assert not summary_due(il(2026, 12, 10, 17, 50))      # US is open
    assert summary_due(il(2026, 12, 10, 23, 25))
    assert not summary_due(il(2026, 12, 11, 2, 30))        # too late (>3h): no 3am summaries
    # Friday: TASE closed 13:50 but the US session is still to come
    assert not summary_due(il(2026, 12, 11, 14, 30))
    # Thanksgiving: no US session, so the summary comes after TASE closes
    assert summary_due(il(2026, 11, 26, 17, 50))
    assert not summary_due(il(2026, 12, 12, 20, 0))        # Saturday


def test_status_line():
    s = mh.status_line(il(2026, 12, 10, 14, 0))
    assert "TASE OPEN until 17:25" in s and "US opens 09:30" in s
