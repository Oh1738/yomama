"""Common provider interface + data models.

Every number carries `source` and `fetched_at` (hard rule 3: show source + timestamp).
Free data is delayed and sometimes wrong - never treat it as exact.
"""

from __future__ import annotations

import datetime as dt
from abc import ABC, abstractmethod

from pydantic import BaseModel, Field

# Sub-unit currencies: Yahoo quotes some exchanges in cents/pence/agorot.
# multiplier converts the sub-unit price into the main currency.
SUBUNIT_CURRENCIES: dict[str, tuple[str, float]] = {
    "ILA": ("ILS", 0.01),  # Israeli agorot -> shekels (TASE)
    "GBp": ("GBP", 0.01),  # pence -> pounds (LSE)
    "GBX": ("GBP", 0.01),
    "ZAc": ("ZAR", 0.01),  # SA cents -> rand
}


def normalize_currency(currency: str | None) -> tuple[str | None, float]:
    """Return (main currency, multiplier). ILA -> ('ILS', 0.01); USD -> ('USD', 1.0)."""
    if currency is None:
        return None, 1.0
    if currency in SUBUNIT_CURRENCIES:
        return SUBUNIT_CURRENCIES[currency]
    return currency, 1.0


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


class ProviderError(RuntimeError):
    """A provider failed. Message must tell the user what to do next."""


class NoDataError(ProviderError):
    """Provider answered but had no data (bad ticker, delisted, or range too short)."""


class RateLimitError(ProviderError):
    """Provider said slow down."""


class PriceBar(BaseModel):
    ticker: str
    date: dt.date
    open: float | None
    high: float | None
    low: float | None
    close: float
    adj_close: float | None
    volume: int | None
    currency: str | None = Field(description="Main currency AFTER sub-unit fix, e.g. ILS not ILA")
    source: str
    fetched_at: dt.datetime


class Quote(BaseModel):
    ticker: str
    price: float
    change_pct: float | None = None
    previous_close: float | None = None
    currency: str | None = None
    quote_time: dt.datetime | None = Field(None, description="When the exchange printed this price (delayed!)")
    source: str
    fetched_at: dt.datetime


class FundamentalValue(BaseModel):
    ticker: str
    field: str
    value: float
    as_of: dt.datetime
    source: str


class NewsItem(BaseModel):
    ticker: str
    headline: str
    summary: str | None = None
    url: str | None = None
    published_at: dt.datetime
    news_source: str | None = None
    source: str
    fetched_at: dt.datetime


class PriceProvider(ABC):
    """Anything that can return daily price history. Swap providers without touching callers."""

    name: str

    @abstractmethod
    def get_history(self, ticker: str, start: dt.date, end: dt.date) -> list[PriceBar]:
        """Daily bars, start and end INCLUSIVE, prices in the main currency (ILS, not agorot)."""

    @abstractmethod
    def get_quote(self, ticker: str) -> Quote:
        """Latest (delayed) price."""

    def supports(self, ticker: str) -> bool:
        return True
