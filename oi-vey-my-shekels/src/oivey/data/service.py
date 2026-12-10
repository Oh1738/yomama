"""MarketData: the one door the rest of the app uses for data.

Cache-first: SQLite is checked before any provider is called. Routing:
  - history + fundamentals: Yahoo (US and TASE)
  - quotes: Finnhub for US when a key is set (fresher), else Yahoo
"""

from __future__ import annotations

import datetime as dt
import logging

from pydantic import BaseModel

from oivey.data.providers.base import (
    CompanyEvent,
    Financials,
    FundamentalValue,
    NoDataError,
    PartialDataError,
    PriceBar,
    PriceProvider,
    ProviderError,
    Quote,
    utcnow,
)
from oivey.data.store import Store

log = logging.getLogger(__name__)

# A bar for day D is treated as final once fetched this long after UTC midnight ending D.
# (TASE and US both close before UTC midnight; the buffer lets Yahoo settle the bar.)
FINAL_AFTER = dt.timedelta(hours=26)
# Cached prices that may still change (today's bar) are reused for this long.
LIVE_TTL = dt.timedelta(minutes=15)
QUOTE_TTL = dt.timedelta(seconds=60)
FUNDAMENTALS_TTL = dt.timedelta(days=1)
FINANCIALS_TTL = dt.timedelta(days=1)
COMPANY_EVENTS_TTL = dt.timedelta(days=3)
PARTIAL_RETRY = dt.timedelta(hours=1)
# If a re-fetched cached day moved more than this, history was re-adjusted (split/dividend).
ADJUST_TOLERANCE = 0.0005


def normalize_ticker(ticker: str) -> str:
    t = ticker.strip().upper()
    if not t:
        raise ValueError("Empty ticker.")
    return t


class FxRate(BaseModel):
    """`rate` units of `quote` per 1 unit of `base` (USD->ILS 3.28 means $1 = 3.28 ILS)."""

    base: str
    quote: str
    rate: float
    on: dt.date
    source: str
    fetched_at: dt.datetime


class HistoryResult(BaseModel):
    ticker: str
    bars: list[PriceBar]
    from_cache: bool
    fetched_range: tuple[dt.date, dt.date] | None = None
    refreshed_for_adjustment: bool = False


class MarketData:
    def __init__(
        self,
        store: Store,
        history_provider: PriceProvider,
        quote_providers: list[PriceProvider] | None = None,
        news_search=None,
    ) -> None:
        self.store = store
        self.history_provider = history_provider
        # Tried in order; first that supports the ticker and succeeds wins.
        self.quote_providers = quote_providers or [history_provider]
        self._quote_cache: dict[str, Quote] = {}
        self._names: dict[str, str | None] = {}
        # Historical news (GDELT); None = not available, callers just skip it.
        self.news_search = news_search

    # ---------------------------------------------------------------- history
    def get_history(
        self,
        ticker: str,
        start: dt.date,
        end: dt.date | None = None,
        now: dt.datetime | None = None,
    ) -> HistoryResult:
        ticker = normalize_ticker(ticker)
        now = now or utcnow()
        today = now.date()
        end = min(end or today, today)
        if start > end:
            return HistoryResult(ticker=ticker, bars=[], from_cache=True)

        missing = self._missing_days(ticker, start, end, now)
        if not missing:
            return HistoryResult(
                ticker=ticker, bars=self.store.get_prices(ticker, start, end), from_cache=True
            )

        fetch_start, fetch_end = min(missing), max(missing)
        refreshed = self._fetch_and_store(ticker, fetch_start, fetch_end)
        if refreshed:
            # Old cached prices were re-adjusted by Yahoo -> refetch the whole requested range.
            fetch_start, fetch_end = start, end
            self._fetch_and_store(ticker, start, end, check_overlap=False)
        return HistoryResult(
            ticker=ticker,
            bars=self.store.get_prices(ticker, start, end),
            from_cache=False,
            fetched_range=(fetch_start, fetch_end),
            refreshed_for_adjustment=refreshed,
        )

    def _missing_days(
        self, ticker: str, start: dt.date, end: dt.date, now: dt.datetime
    ) -> list[dt.date]:
        fetches = self.store.get_fetches(ticker)
        missing: list[dt.date] = []
        day = start
        while day <= end:
            if not any(self._covers(f, day, now) for f in fetches):
                missing.append(day)
            day += dt.timedelta(days=1)
        return missing

    @staticmethod
    def _covers(fetch: tuple[dt.date, dt.date, dt.datetime], day: dt.date, now: dt.datetime) -> bool:
        f_start, f_end, fetched_at = fetch
        if not (f_start <= day <= f_end):
            return False
        day_end_utc = dt.datetime.combine(day, dt.time(), tzinfo=dt.timezone.utc)
        if fetched_at >= day_end_utc + FINAL_AFTER:
            return True  # fetched well after that day closed -> final
        return now - fetched_at < LIVE_TTL  # possibly partial -> only briefly reusable

    def _fetch_and_store(
        self, ticker: str, start: dt.date, end: dt.date, check_overlap: bool = True
    ) -> bool:
        """Fetch [start, end] from the provider. Returns True if cached history turned out stale
        (split/dividend re-adjustment) and was wiped."""
        anchor: PriceBar | None = None
        fetch_start = start
        if check_overlap:
            # Re-fetch the last cached bar before `start` and compare: if Yahoo re-adjusted
            # history (split or dividend), our old cached numbers are wrong.
            prior = self.store.get_prices(ticker, start - dt.timedelta(days=10), start - dt.timedelta(days=1))
            if prior:
                anchor = prior[-1]
                fetch_start = anchor.date

        bars = self.history_provider.get_history(ticker, fetch_start, end)
        fetched_at = bars[0].fetched_at if bars else utcnow()

        if anchor is not None:
            new_anchor = next((b for b in bars if b.date == anchor.date), None)
            if new_anchor is not None and self._adjusted(anchor, new_anchor):
                log.warning("%s history was re-adjusted (split/dividend); refreshing cache", ticker)
                self._wipe_prices(ticker)
                return True

        self.store.upsert_prices(bars)
        self.store.record_fetch(ticker, start, end, self.history_provider.name, fetched_at)
        return False

    @staticmethod
    def _adjusted(old: PriceBar, new: PriceBar) -> bool:
        def moved(a: float | None, b: float | None) -> bool:
            if a is None or b is None or a == 0:
                return False
            return abs(b - a) / abs(a) > ADJUST_TOLERANCE

        return moved(old.close, new.close) or moved(old.adj_close, new.adj_close)

    def _wipe_prices(self, ticker: str) -> None:
        with self.store.conn:
            self.store.conn.execute("DELETE FROM prices WHERE ticker=?", (ticker,))
            self.store.conn.execute("DELETE FROM price_fetches WHERE ticker=?", (ticker,))

    # ------------------------------------------------------------------ quote
    def get_quote(self, ticker: str, now: dt.datetime | None = None) -> Quote:
        ticker = normalize_ticker(ticker)
        now = now or utcnow()
        cached = self._quote_cache.get(ticker)
        if cached and now - cached.fetched_at < QUOTE_TTL:
            return cached
        errors: list[str] = []
        for provider in self.quote_providers:
            if not provider.supports(ticker):
                continue
            try:
                quote = provider.get_quote(ticker)
            except ProviderError as exc:
                errors.append(f"{provider.name}: {exc}")
                continue
            self._quote_cache[ticker] = quote
            return quote
        raise ProviderError(f"No quote for {ticker}. " + (" | ".join(errors) or "No provider supports it."))

    # ----------------------------------------------------------- fundamentals
    def get_fundamentals(self, ticker: str, now: dt.datetime | None = None) -> list[FundamentalValue]:
        ticker = normalize_ticker(ticker)
        now = now or utcnow()
        cached = self.store.get_fundamentals(ticker)
        if cached and all(now - v.as_of < FUNDAMENTALS_TTL for v in cached):
            return cached
        getter = getattr(self.history_provider, "get_fundamentals", None)
        if getter is None:
            raise ProviderError(f"{self.history_provider.name} has no fundamentals.")
        fresh = getter(ticker)
        self.store.replace_fundamentals(ticker, self.history_provider.name, fresh)
        return self.store.get_fundamentals(ticker)


    # ------------------------------------------------------------ financials
    def get_financials(self, ticker: str, now: dt.datetime | None = None) -> Financials:
        ticker = normalize_ticker(ticker)
        now = now or utcnow()
        cached = self.store.get_financials(ticker)
        if cached and now - cached.fetched_at < FINANCIALS_TTL:
            return cached
        getter = getattr(self.history_provider, "get_financials", None)
        if getter is None:
            raise ProviderError(f"{self.history_provider.name} has no financial statements.")
        fresh = getter(ticker)
        self.store.put_financials(fresh)
        return fresh

    # ------------------------------------------------------------------ news
    def news_providers_for(self, ticker: str) -> list[PriceProvider]:
        """News sources for this ticker, best first (Finnhub for US when keyed, then Yahoo)."""
        return [p for p in self.quote_providers if hasattr(p, "get_company_news") and p.supports(ticker)]

    def news_provider_for(self, ticker: str) -> PriceProvider | None:
        found = self.news_providers_for(ticker)
        return found[0] if found else None

    def get_company_news(self, ticker: str, days: int = 7, now: dt.datetime | None = None) -> list:
        """Recent headlines from the first source that answers; [] if none covers the ticker.

        Raises the last ProviderError only if every source failed.
        """
        ticker = normalize_ticker(ticker)
        today = (now or utcnow()).date()
        last_error: ProviderError | None = None
        for provider in self.news_providers_for(ticker):
            try:
                return provider.get_company_news(ticker, today - dt.timedelta(days=days), today)
            except ProviderError as exc:
                log.warning("news from %s failed for %s: %s", provider.name, ticker, exc)
                last_error = exc
        if last_error is not None:
            raise last_error
        return []

    # -------------------------------------------------------------- earnings
    def get_earnings_dates(self, ticker: str) -> list[dt.date]:
        getter = getattr(self.history_provider, "get_earnings_dates", None)
        if getter is None:
            return []
        return getter(normalize_ticker(ticker))

    def get_company_events(self, ticker: str, now: dt.datetime | None = None) -> list[CompanyEvent]:
        """Past earnings / splits / dividends, cached in the events table for a few days.
        A provider without this ability -> []. A failed refresh falls back to the old cache."""
        ticker = normalize_ticker(ticker)
        now = now or utcnow()
        getter = getattr(self.history_provider, "get_company_events", None)
        if getter is None:
            return []
        mark = f"company_events:{ticker}"
        last = self.store.get_mark(mark)
        if last is not None and now - last < COMPANY_EVENTS_TTL:
            return self.store.get_company_events(ticker)
        try:
            fresh = getter(ticker)
        except PartialDataError as exc:
            # Keep what came back, but try again in an hour instead of in a few days.
            log.warning("%s", exc)
            fresh = list(exc.data)
            got = {e.kind for e in fresh}
            # a part that failed now (e.g. earnings) keeps its older cached rows
            fresh += [e for e in self.store.get_company_events(ticker) if e.kind not in got]
            self.store.replace_company_events(ticker, fresh)
            self.store.set_mark(mark, now - COMPANY_EVENTS_TTL + PARTIAL_RETRY)
            return self.store.get_company_events(ticker)
        except ProviderError:
            if last is not None:
                log.warning("company events refresh failed for %s; using cache from %s", ticker, last)
                return self.store.get_company_events(ticker)
            raise
        self.store.replace_company_events(ticker, fresh)
        self.store.set_mark(mark, now)
        return self.store.get_company_events(ticker)

    def get_company_name(self, ticker: str) -> str | None:
        ticker = normalize_ticker(ticker)
        if ticker not in self._names:
            getter = getattr(self.history_provider, "get_company_name", None)
            self._names[ticker] = getter(ticker) if getter else None
        return self._names[ticker]

    # -------------------------------------------------------------------- fx
    def get_fx_rate(
        self, base: str, quote: str, on: dt.date | None = None, now: dt.datetime | None = None
    ) -> FxRate:
        """Latest daily FX close on or before `on`, from Yahoo pairs like USDILS=X (cached)."""
        now = now or utcnow()
        on = on or now.date()
        if base == quote:
            return FxRate(base=base, quote=quote, rate=1.0, on=on, source="identity", fetched_at=now)
        pair = f"{base}{quote}=X"
        bars = self.get_history(pair, on - dt.timedelta(days=10), on, now=now).bars
        if not bars:
            raise NoDataError(f"No {base}->{quote} exchange rate near {on} (Yahoo {pair}).")
        last = bars[-1]
        return FxRate(
            base=base, quote=quote, rate=last.close, on=last.date,
            source=f"{last.source}:{pair}", fetched_at=last.fetched_at,
        )


def build_market_data(settings=None) -> MarketData:
    """Wire up the real providers from .env settings."""
    from oivey.config import load_settings
    from oivey.data.providers.finnhub import FinnhubProvider
    from oivey.data.providers.gdelt import GdeltClient
    from oivey.data.providers.yahoo import YahooProvider

    settings = settings or load_settings()
    yahoo = YahooProvider()
    quote_providers: list[PriceProvider] = []
    if settings.finnhub_api_key:
        quote_providers.append(FinnhubProvider(settings.finnhub_api_key))
    quote_providers.append(yahoo)
    return MarketData(Store(settings.db_path), yahoo, quote_providers, news_search=GdeltClient())
