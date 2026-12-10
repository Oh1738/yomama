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


class PartialDataError(ProviderError):
    """Some parts came back, some failed. `.data` holds what did come back."""

    def __init__(self, message: str, data: object) -> None:
        super().__init__(message)
        self.data = data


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


class CompanyEvent(BaseModel):
    """Something the company itself did on a day: earnings report, split, dividend."""

    ticker: str
    date: dt.date
    kind: str = Field(description="earnings | split | dividend")
    title: str
    source: str
    fetched_at: dt.datetime


class StatementPeriod(BaseModel):
    """One reporting period. values use our canonical field names (see yahoo.FIELD_MAP)."""

    period_end: dt.date
    values: dict[str, float]


class Financials(BaseModel):
    """Company statements + dividend history.

    IMPORTANT: statement values are in `financial_currency` (TEVA reports in USD), while
    prices and dividends are in `price_currency` (TEVA trades in ILS). Never divide one by
    the other without an FX conversion.
    """

    ticker: str
    financial_currency: str | None
    price_currency: str | None
    annual: list[StatementPeriod] = Field(default_factory=list, description="newest first")
    quarterly: list[StatementPeriod] = Field(default_factory=list, description="newest first")
    dividends: list[tuple[dt.date, float]] = Field(
        default_factory=list, description="(ex-date, amount per share) in price_currency, oldest first"
    )
    shares_outstanding: float | None = None
    held_pct_institutions: float | None = None
    sector: str | None = None
    quote_type: str | None = None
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
