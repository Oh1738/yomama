import datetime as dt

import pandas as pd
import pytest

from oivey.data.providers.base import PriceBar, PriceProvider, Quote
from oivey.data.store import Store

NOW = dt.datetime(2026, 12, 10, 12, 0, tzinfo=dt.timezone.utc)


class FakeYfTicker:
    """Stands in for yfinance.Ticker: same attributes we use, fixed data, no network."""

    def __init__(self, df: pd.DataFrame, currency: str | None, fast_info=None, info=None):
        self._df = df
        self.history_metadata = {"currency": currency} if currency else {}
        self.fast_info = fast_info or {}
        self.info = info or {}
        self.history_calls = []

    def history(self, **kwargs):
        self.history_calls.append(kwargs)
        return self._df


def make_df(rows, tz="Asia/Jerusalem"):
    """rows: list of (date_str, open, high, low, close, adj_close, volume)."""
    idx = pd.DatetimeIndex([pd.Timestamp(r[0]) for r in rows]).tz_localize(tz)
    return pd.DataFrame(
        {
            "Open": [r[1] for r in rows],
            "High": [r[2] for r in rows],
            "Low": [r[3] for r in rows],
            "Close": [r[4] for r in rows],
            "Adj Close": [r[5] for r in rows],
            "Volume": [r[6] for r in rows],
        },
        index=idx,
    )


class FakeProvider(PriceProvider):
    """Deterministic provider: one bar per weekday, close = 100 + day-of-year * factor."""

    name = "fake"

    def __init__(self, factor: float = 1.0):
        self.calls: list[tuple[dt.date, dt.date]] = []
        self.factor = factor
        self.fetched_at = NOW

    def get_history(self, ticker, start, end):
        self.calls.append((start, end))
        bars, d = [], start
        while d <= end:
            if d.weekday() < 5:
                px = (100 + d.timetuple().tm_yday) * self.factor
                bars.append(
                    PriceBar(
                        ticker=ticker, date=d, open=px, high=px, low=px, close=px, adj_close=px,
                        volume=1000, currency="USD", source=self.name, fetched_at=self.fetched_at,
                    )
                )
            d += dt.timedelta(days=1)
        return bars

    def get_quote(self, ticker):
        self.calls.append(("quote", ticker))
        return Quote(ticker=ticker, price=1.0, currency="USD", source=self.name, fetched_at=self.fetched_at)


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()
