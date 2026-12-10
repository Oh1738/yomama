"""Finnhub (free key): live-ish US quotes + company news, for the watcher.

Free tier ~60 calls/min, personal non-commercial use. Candles/history and non-US
quotes are premium -> history stays on Yahoo. Verify limits at https://finnhub.io/pricing.
The key goes in the request header, not the URL, so it never lands in logs.
"""

from __future__ import annotations

import datetime as dt
import threading
import time
from collections import deque
from collections.abc import Callable

import requests

from oivey.data.providers.base import (
    NewsItem,
    NoDataError,
    PriceBar,
    PriceProvider,
    ProviderError,
    Quote,
    RateLimitError,
    utcnow,
)

SOURCE = "finnhub"
BASE_URL = "https://finnhub.io/api/v1"


class RateLimiter:
    """Sliding window: at most `max_calls` in any `period` seconds. Blocks (sleeps) when full."""

    def __init__(
        self,
        max_calls: int,
        period: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.max_calls = max_calls
        self.period = period
        self._clock = clock
        self._sleep = sleep
        self._calls: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        with self._lock:
            while True:
                now = self._clock()
                while self._calls and now - self._calls[0] >= self.period:
                    self._calls.popleft()
                if len(self._calls) < self.max_calls:
                    self._calls.append(now)
                    return
                self._sleep(self.period - (now - self._calls[0]))


class FinnhubProvider(PriceProvider):
    name = SOURCE

    def __init__(
        self,
        api_key: str,
        session: requests.Session | None = None,
        limiter: RateLimiter | None = None,
        timeout: float = 10.0,
    ) -> None:
        if not api_key:
            raise ProviderError(
                "No Finnhub key. Get a free one at https://finnhub.io/register and put "
                "FINNHUB_API_KEY=... in your .env file."
            )
        self._session = session or requests.Session()
        self._session.headers["X-Finnhub-Token"] = api_key
        # Stay a bit under the ~60/min free limit.
        self._limiter = limiter or RateLimiter(max_calls=55, period=60.0)
        self._timeout = timeout

    def supports(self, ticker: str) -> bool:
        # Free tier = US only. US tickers on Yahoo have no exchange suffix (BRK-B ok, TEVA.TA not).
        return "." not in ticker

    def _get(self, path: str, params: dict) -> object:
        self._limiter.acquire()
        try:
            resp = self._session.get(f"{BASE_URL}{path}", params=params, timeout=self._timeout)
        except requests.RequestException as exc:
            raise ProviderError(f"Finnhub unreachable ({exc.__class__.__name__}). Check your internet.") from exc
        if resp.status_code == 429:
            raise RateLimitError("Finnhub rate limit hit (free tier ~60/min). Wait a minute and retry.")
        if resp.status_code in (401, 403):
            raise ProviderError(
                f"Finnhub refused the request (HTTP {resp.status_code}). Check FINNHUB_API_KEY in .env; "
                "this data may also be premium-only."
            )
        if resp.status_code != 200:
            raise ProviderError(f"Finnhub error HTTP {resp.status_code}. Try again later.")
        try:
            return resp.json()
        except ValueError as exc:
            raise ProviderError("Finnhub returned something that isn't JSON. Try again later.") from exc

    def get_quote(self, ticker: str) -> Quote:
        if not self.supports(ticker):
            raise ProviderError(f"Finnhub free tier has no quotes for {ticker} (non-US). Use Yahoo.")
        data = self._get("/quote", {"symbol": ticker})
        if not isinstance(data, dict):
            raise ProviderError("Finnhub quote response had an unexpected shape.")
        price = data.get("c")
        # Unknown symbols come back as all zeros instead of an error.
        if not price:
            raise NoDataError(f"Finnhub has no quote for {ticker}. Check the ticker spelling.")
        ts = data.get("t")
        return Quote(
            ticker=ticker,
            price=float(price),
            previous_close=float(data["pc"]) if data.get("pc") else None,
            change_pct=float(data["dp"]) if data.get("dp") is not None else None,
            currency="USD",
            quote_time=dt.datetime.fromtimestamp(ts, dt.timezone.utc) if ts else None,
            source=SOURCE,
            fetched_at=utcnow(),
        )

    def get_history(self, ticker: str, start: dt.date, end: dt.date) -> list[PriceBar]:
        raise ProviderError("Finnhub candles are premium. History comes from Yahoo.")

    def get_company_news(self, ticker: str, start: dt.date, end: dt.date) -> list[NewsItem]:
        data = self._get(
            "/company-news", {"symbol": ticker, "from": start.isoformat(), "to": end.isoformat()}
        )
        if not isinstance(data, list):
            raise ProviderError("Finnhub news response had an unexpected shape.")
        now = utcnow()
        items: list[NewsItem] = []
        for row in data:
            if not isinstance(row, dict) or not row.get("headline") or not row.get("datetime"):
                continue
            items.append(
                NewsItem(
                    ticker=ticker,
                    headline=row["headline"],
                    summary=row.get("summary") or None,
                    url=row.get("url") or None,
                    published_at=dt.datetime.fromtimestamp(row["datetime"], dt.timezone.utc),
                    news_source=row.get("source") or None,
                    source=SOURCE,
                    fetched_at=now,
                )
            )
        return items
