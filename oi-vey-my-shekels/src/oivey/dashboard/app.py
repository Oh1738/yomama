"""The local dashboard server: FastAPI on http://127.0.0.1:8765 (this PC only, no login).

    oivey-dash            # your real data (Yahoo, cached in data/oivey.db)
    oivey-dash --sample   # made-up demo data in a throwaway DB, badge "SAMPLE DATA"

The only write is your decision on a pick (approve / reject / wait 24h + your reason). There is
no buy button and no broker connection - approving logs a journal entry, nothing else.
"""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import threading
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Literal, TypeVar
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi import Path as FPath
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from oivey.data.providers.base import ProviderError, utcnow
from oivey.data.service import MarketData, build_market_data
from oivey.journal import JournalError
from oivey.money_health.behavior import decide_with_guard
from oivey.strategies.analyze import sync_cards

from . import data

log = logging.getLogger("oivey.dashboard")
STATIC = Path(__file__).parent / "static"
LOCAL_HOSTS = ["127.0.0.1", "localhost"]
CSRF_HEADER = "x-oivey"  # a custom header: browsers must preflight it cross-site, and we never allow that
T = TypeVar("T")


class Decision(BaseModel):
    decision: Literal["approve", "reject", "wait"]
    reason: Annotated[str, Field(min_length=3, max_length=1000)]


class _State:
    """Lazily built MarketData + one lock (SQLite + caches, used from FastAPI's worker threads)."""

    def __init__(self, factory: Callable[[], MarketData], sample: bool,
                 clock: Callable[[], dt.datetime] | None = None) -> None:
        self._factory, self.sample, self._md = factory, sample, None
        self.clock = clock or utcnow
        self.lock = threading.RLock()

    @property
    def md(self) -> MarketData:
        if self._md is None:
            self._md = self._factory()
            sync_cards(self._md.store)
        return self._md

    def run(self, fn: Callable[[MarketData, dt.datetime], T]) -> T:
        with self.lock:
            try:
                return fn(self.md, self.clock())
            except JournalError as exc:
                raise HTTPException(400, str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            except ProviderError as exc:
                raise HTTPException(502, f"Data source problem: {exc}") from exc


def _same_origin(request: Request) -> bool:
    origin = request.headers.get("origin")
    if origin is None:
        return True  # same-origin GETs and non-browser clients; POSTs also need the custom header
    return urlsplit(origin).netloc == request.headers.get("host")


def create_app(
    factory: Callable[[], MarketData] = build_market_data,
    sample: bool = False,
    allowed_hosts: list[str] | None = None,
    clock: Callable[[], dt.datetime] | None = None,
) -> FastAPI:
    state = _State(factory, sample, clock)
    app = FastAPI(title="Oi Vey My Shekels dashboard", docs_url=None, redoc_url=None, openapi_url=None)
    # Blocks DNS-rebinding: a web page can't reach this server under some other host name.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts or LOCAL_HOSTS)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.middleware("http")
    async def no_cache(request: Request, call_next):
        resp = await call_next(request)
        if request.url.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["X-Frame-Options"] = "DENY"
        return resp

    @app.exception_handler(HTTPException)
    async def http_error(_request: Request, exc: HTTPException):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    def wrap(payload: dict) -> dict:
        payload["sample"] = state.sample
        return payload

    def page(fn: Callable[[MarketData, dt.datetime], dict]) -> dict:
        """A page payload + the header (market status, watcher times) every page shows."""
        def go(md: MarketData, now: dt.datetime) -> dict:
            out = fn(md, now)
            out.setdefault("header", data.header(md.store, now))
            return out
        return wrap(state.run(go))

    @app.get("/api/dash")
    def dash(days: Annotated[int, Query(ge=30, le=3650)] = 365) -> dict:
        return wrap(state.run(lambda md, now: data.dash(md, now=now, days=days)))

    @app.get("/api/picks")
    def picks() -> dict:
        return page(lambda md, now: data.picks_page(md, now=now))

    @app.get("/api/chart/{ticker}")
    def chart(ticker: Annotated[str, FPath(min_length=1, max_length=20, pattern=r"^[A-Za-z0-9.\-^=]+$")],
              years: Annotated[int, Query(ge=1, le=20)] = 1) -> dict:
        return wrap(state.run(lambda md, now: data.stock_chart(md, ticker, years=years, now=now)))

    @app.get("/api/watcher")
    def watcher() -> dict:
        return page(lambda md, now: data.watcher_page(md, now=now))

    @app.get("/api/strategies")
    def strategies() -> dict:
        return page(lambda md, now: data.strategies_page(md, now=now))

    @app.get("/api/scoreboard")
    def board() -> dict:
        return page(lambda md, now: data.scoreboard_data(md, now))

    @app.post("/api/picks/{pick_id}/decision")
    def decision(pick_id: int, body: Decision, request: Request) -> dict:
        """Journal the user's decision. Never buys: the user places orders in his own broker."""
        if request.headers.get(CSRF_HEADER) != "1" or not _same_origin(request):
            raise HTTPException(403, "Decisions can only be sent from the dashboard page itself.")
        if not request.headers.get("content-type", "").startswith("application/json"):
            raise HTTPException(415, "Send JSON.")

        def go(md: MarketData, now: dt.datetime) -> dict:
            out = decide_with_guard(md, pick_id, body.decision, body.reason, now=now)
            card = data.pick_card(out.pick, now, None, None)  # the page reloads the full dashboard next
            if out.auto_waited:
                msg = (f"NOT approved yet - behavior guard. {out.guard.reason} A 24h cooling-off started. "
                       "Look at the crisis card below, then approve again after the wait if you still want it.")
            else:
                msg = {"approve": "Approved in your journal. Nothing was bought - if you buy, do it in your broker "
                                  "and then log the trade.",
                       "reject": "Rejected and journaled. The scoreboard keeps tracking it anyway, to test your gut.",
                       "wait": "Cooling off for 24h. Look again tomorrow."}[body.decision]
            return {"pick": card, "message": msg, "auto_waited": out.auto_waited,
                    "guard": out.guard.model_dump() if out.guard else None, "guard_error": out.guard_error,
                    "crisis_lines": out.crisis_lines}
        return wrap(state.run(go))

    return app


def main(argv: list[str] | None = None) -> int:
    import uvicorn

    ap = argparse.ArgumentParser(prog="oivey-dash", description="Local dashboard (style A Terminal). Never trades.")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1", choices=["127.0.0.1", "localhost"],
                    help="this PC only: the dashboard has no login")
    ap.add_argument("--sample", action="store_true", help="made-up demo data in a throwaway DB")
    ap.add_argument("--no-browser", action="store_true", help="don't open the browser")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if args.sample:
        from .sample import build_sample_market_data

        app = create_app(build_sample_market_data, sample=True)
    else:
        app = create_app()
    url = f"http://localhost:{args.port}/"
    print(f"Oi Vey My Shekels dashboard: {url}  (Ctrl+C to stop)")
    if not args.no_browser:
        threading.Timer(1.0, webbrowser.open, args=(url,)).start()
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
