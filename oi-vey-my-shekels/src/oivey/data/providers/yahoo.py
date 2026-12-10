"""Yahoo Finance via yfinance. Free, no key, UNOFFICIAL - it can break without warning.

TASE tickers end in `.TA` and Yahoo prices them in agorot (ILA). We convert to shekels
(ILS) here so nothing downstream ever sees agorot.
"""

from __future__ import annotations

import datetime as dt
import logging
import math
from collections.abc import Callable
from typing import Any

from oivey.data.providers.base import (
    FundamentalValue,
    NoDataError,
    PriceBar,
    PriceProvider,
    ProviderError,
    Quote,
    normalize_currency,
    utcnow,
)

log = logging.getLogger(__name__)

SOURCE = "yahoo"

# Ratio-type fields: unit-free, so no currency conversion needed.
# Money-denominated fields (market cap, EPS...) come later with explicit currency handling.
FUNDAMENTAL_FIELDS = (
    "trailingPE",
    "forwardPE",
    "pegRatio",
    "trailingPegRatio",
    "priceToBook",
    "returnOnEquity",
    "returnOnAssets",
    "profitMargins",
    "operatingMargins",
    "grossMargins",
    "debtToEquity",
    "currentRatio",
    "quickRatio",
    "dividendYield",
    "payoutRatio",
    "revenueGrowth",
    "earningsGrowth",
    "beta",
)


# Yahoo reports these in PERCENT (AAPL dividendYield 0.31 = 0.31%, debtToEquity 84 = 84%)
# while the rest are fractions (ROE 1.42 = 142%). Convert so EVERY ratio we store is a fraction.
PERCENT_FIELDS = {"dividendYield", "debtToEquity"}


def _num(value: Any) -> float | None:
    """NaN / None / garbage -> None."""
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else f


def _guess_currency(ticker: str) -> str | None:
    """Last-resort fallback only when Yahoo did not tell us the currency."""
    if ticker.upper().endswith(".TA"):
        return "ILA"
    return None


class YahooProvider(PriceProvider):
    name = SOURCE

    def __init__(self, ticker_factory: Callable[[str], Any] | None = None) -> None:
        if ticker_factory is None:
            import yfinance as yf

            ticker_factory = yf.Ticker
        self._ticker_factory = ticker_factory

    # ---------------------------------------------------------------- history
    def get_history(self, ticker: str, start: dt.date, end: dt.date) -> list[PriceBar]:
        if end < start:
            raise ValueError(f"end {end} is before start {start}")
        t = self._ticker_factory(ticker)
        try:
            # yfinance `end` is exclusive -> +1 day so our `end` is inclusive.
            df = t.history(
                start=start.isoformat(),
                end=(end + dt.timedelta(days=1)).isoformat(),
                interval="1d",
                auto_adjust=False,
                actions=False,
                repair=False,
            )
        except Exception as exc:  # yfinance raises many different things
            raise ProviderError(
                f"Yahoo failed for {ticker}: {str(exc).rstrip('.')}. Yahoo is unofficial and sometimes breaks - "
                "check your internet, try again in a few minutes, or update yfinance "
                "(pip install -U yfinance)."
            ) from exc

        fetched_at = utcnow()
        if df is None or df.empty:
            if (end - start).days >= 7:
                raise NoDataError(
                    f"Yahoo returned no prices for {ticker} between {start} and {end}. "
                    "Check the ticker spelling (TASE stocks need '.TA', e.g. TEVA.TA) "
                    "or whether it is delisted."
                )
            return []  # short range over a weekend/holiday is legitimately empty

        raw_currency = self._currency_from(t, ticker)
        currency, mult = normalize_currency(raw_currency)

        bars: list[PriceBar] = []
        for ts, row in df.iterrows():
            day = ts.date() if hasattr(ts, "date") else dt.date.fromisoformat(str(ts)[:10])
            if day < start or day > end:
                continue
            close = _num(row.get("Close"))
            if close is None:
                continue
            vol = _num(row.get("Volume"))
            bars.append(
                PriceBar(
                    ticker=ticker,
                    date=day,
                    open=self._scale(row.get("Open"), mult),
                    high=self._scale(row.get("High"), mult),
                    low=self._scale(row.get("Low"), mult),
                    close=close * mult,
                    adj_close=self._scale(row.get("Adj Close"), mult),
                    volume=int(vol) if vol is not None else None,
                    currency=currency,
                    source=SOURCE,
                    fetched_at=fetched_at,
                )
            )
        return bars

    @staticmethod
    def _scale(value: Any, mult: float) -> float | None:
        v = _num(value)
        return None if v is None else v * mult

    @staticmethod
    def _currency_from(t: Any, ticker: str) -> str | None:
        # yfinance returns its own mapping type (HistoryMetadata), not a plain dict.
        try:
            cur = t.history_metadata.get("currency")
        except Exception:
            cur = None
        if not cur:
            cur = _guess_currency(ticker)
            log.warning("Yahoo gave no currency for %s; assuming %s", ticker, cur)
        return cur

    # ------------------------------------------------------------------ quote
    def get_quote(self, ticker: str) -> Quote:
        t = self._ticker_factory(ticker)
        try:
            fi = t.fast_info
            price = _num(fi["last_price"])
            prev = _num(fi["previous_close"])
            raw_currency = fi["currency"] or _guess_currency(ticker)
        except Exception as exc:
            raise ProviderError(
                f"Yahoo quote failed for {ticker}: {exc}. Check the ticker or try again later."
            ) from exc
        if price is None:
            raise NoDataError(f"Yahoo has no current price for {ticker}. Check the ticker spelling.")
        currency, mult = normalize_currency(raw_currency)
        prev_main = prev * mult if prev is not None else None
        change = ((price - prev) / prev * 100) if prev else None
        return Quote(
            ticker=ticker,
            price=price * mult,
            previous_close=prev_main,
            change_pct=change,
            currency=currency,
            quote_time=None,  # fast_info has no trade timestamp; Yahoo is ~15-20 min delayed
            source=SOURCE,
            fetched_at=utcnow(),
        )

    # ----------------------------------------------------------- fundamentals
    def get_fundamentals(self, ticker: str) -> list[FundamentalValue]:
        t = self._ticker_factory(ticker)
        try:
            info = t.info or {}
        except Exception as exc:
            raise ProviderError(f"Yahoo fundamentals failed for {ticker}: {exc}. Try again later.") from exc
        now = utcnow()
        out: list[FundamentalValue] = []
        for field in FUNDAMENTAL_FIELDS:
            v = _num(info.get(field))
            if v is not None and field in PERCENT_FIELDS:
                v = v / 100
            if v is not None:
                out.append(FundamentalValue(ticker=ticker, field=field, value=v, as_of=now, source=SOURCE))
        if not out:
            raise NoDataError(f"Yahoo has no fundamentals for {ticker}.")
        return out
