import datetime as dt
import math

import pytest

from conftest import FakeYfTicker, make_df
from oivey.data.providers.base import NoDataError, ProviderError, normalize_currency
from oivey.data.providers.yahoo import YahooProvider

TASE_ROWS = [
    ("2026-12-07", 6000.0, 6100.0, 5900.0, 6050.0, 6040.0, 12345),
    ("2026-12-08", 6050.0, 6200.0, 6000.0, 6150.0, 6140.0, 23456),
]


def test_normalize_currency():
    assert normalize_currency("ILA") == ("ILS", 0.01)
    assert normalize_currency("USD") == ("USD", 1.0)
    assert normalize_currency(None) == (None, 1.0)


def test_tase_agorot_converted_to_shekels():
    fake = FakeYfTicker(make_df(TASE_ROWS), currency="ILA")
    bars = YahooProvider(lambda t: fake).get_history("TEVA.TA", dt.date(2026, 12, 7), dt.date(2026, 12, 8))
    assert len(bars) == 2
    b = bars[0]
    assert b.currency == "ILS"
    assert math.isclose(b.close, 60.50)
    assert math.isclose(b.open, 60.00)
    assert math.isclose(b.adj_close, 60.40)
    assert b.volume == 12345  # volume is shares, never divided
    assert b.source == "yahoo" and b.fetched_at.tzinfo is not None


def test_tase_without_currency_metadata_falls_back_to_ila():
    fake = FakeYfTicker(make_df(TASE_ROWS), currency=None)
    bars = YahooProvider(lambda t: fake).get_history("TEVA.TA", dt.date(2026, 12, 7), dt.date(2026, 12, 8))
    assert bars[0].currency == "ILS" and math.isclose(bars[0].close, 60.50)


def test_us_prices_untouched_and_end_is_inclusive():
    rows = [("2026-12-08", 200.0, 201.0, 199.0, 200.5, 200.4, 999)]
    fake = FakeYfTicker(make_df(rows, tz="America/New_York"), currency="USD")
    bars = YahooProvider(lambda t: fake).get_history("AAPL", dt.date(2026, 12, 8), dt.date(2026, 12, 8))
    assert bars[0].close == 200.5 and bars[0].currency == "USD"
    # yfinance end is exclusive, so we must ask for end + 1 day
    assert fake.history_calls[0]["end"] == "2026-12-09"
    assert fake.history_calls[0]["auto_adjust"] is False


def test_nan_close_rows_skipped_and_nan_fields_become_none():
    nan = float("nan")
    rows = [
        ("2026-12-07", nan, nan, nan, nan, nan, nan),
        ("2026-12-08", nan, 1.0, 1.0, 1.0, nan, nan),
    ]
    fake = FakeYfTicker(make_df(rows, tz="America/New_York"), currency="USD")
    bars = YahooProvider(lambda t: fake).get_history("X", dt.date(2026, 12, 7), dt.date(2026, 12, 8))
    assert len(bars) == 1
    assert bars[0].open is None and bars[0].adj_close is None and bars[0].volume is None


def test_empty_long_range_is_no_data_error():
    import pandas as pd

    fake = FakeYfTicker(pd.DataFrame(), currency=None)
    with pytest.raises(NoDataError, match=".TA"):
        YahooProvider(lambda t: fake).get_history("NOPE", dt.date(2026, 11, 1), dt.date(2026, 12, 1))


def test_empty_weekend_range_is_just_empty():
    import pandas as pd

    fake = FakeYfTicker(pd.DataFrame(), currency=None)
    assert YahooProvider(lambda t: fake).get_history("AAPL", dt.date(2026, 12, 5), dt.date(2026, 12, 6)) == []


def test_yfinance_exception_wrapped():
    class Boom:
        history_metadata = {}

        def history(self, **kw):
            raise ConnectionError("network down")

    with pytest.raises(ProviderError, match="pip install -U yfinance"):
        YahooProvider(lambda t: Boom()).get_history("AAPL", dt.date(2026, 12, 1), dt.date(2026, 12, 8))


def test_quote_tase_converted():
    fake = FakeYfTicker(
        make_df(TASE_ROWS), currency="ILA",
        fast_info={"last_price": 6150.0, "previous_close": 6000.0, "currency": "ILA"},
    )
    q = YahooProvider(lambda t: fake).get_quote("TEVA.TA")
    assert q.currency == "ILS" and math.isclose(q.price, 61.5) and math.isclose(q.previous_close, 60.0)
    assert math.isclose(q.change_pct, 2.5)


def test_fundamentals_only_ratio_fields_and_nan_dropped():
    fake = FakeYfTicker(
        make_df(TASE_ROWS), currency="USD",
        info={"trailingPE": 25.0, "returnOnEquity": float("nan"), "marketCap": 3e12, "debtToEquity": "x"},
    )
    vals = YahooProvider(lambda t: fake).get_fundamentals("AAPL")
    assert [(v.field, v.value) for v in vals] == [("trailingPE", 25.0)]


def test_currency_read_from_non_dict_metadata():
    """Live yfinance returns a HistoryMetadata mapping, not a dict (bug found in live check)."""
    from collections.abc import Mapping

    class Meta(Mapping):
        def __init__(self, d):
            self._d = d

        def __getitem__(self, k):
            return self._d[k]

        def __iter__(self):
            return iter(self._d)

        def __len__(self):
            return len(self._d)

    rows = [("2026-12-08", 200.0, 201.0, 199.0, 200.5, 200.4, 999)]
    fake = FakeYfTicker(make_df(rows, tz="America/New_York"), currency=None)
    fake.history_metadata = Meta({"currency": "USD"})
    bars = YahooProvider(lambda t: fake).get_history("AAPL", dt.date(2026, 12, 8), dt.date(2026, 12, 8))
    assert bars[0].currency == "USD"


def test_percent_fields_converted_to_fractions():
    fake = FakeYfTicker(make_df(TASE_ROWS), currency="USD",
                        info={"dividendYield": 0.31, "debtToEquity": 84.286, "returnOnEquity": 1.42})
    vals = {v.field: v.value for v in YahooProvider(lambda t: fake).get_fundamentals("AAPL")}
    assert math.isclose(vals["dividendYield"], 0.0031)
    assert math.isclose(vals["debtToEquity"], 0.84286)
    assert vals["returnOnEquity"] == 1.42
