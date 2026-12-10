"""The watcher: checks your holdings + watchlist while the market is open, silent unless a
trigger fires. It is a separate background job - the MCP server only runs when Claude calls it.

Windows Task Scheduler runs `pythonw -m oivey.watcher` every 5 minutes (scripts/install-watcher.ps1).
Each run exits at once when no market is open, so it costs nothing at night.

Triggers (thresholds in settings - see oivey_settings / `oivey-watch --set`):
  move       stock moved more than move_alert_pct today (again at 2x, 3x...)
  stop_loss  holding fell to your stop price, or stop_loss_pct below your average cost
  score_drop overall strategy score fell score_drop_points since the last check   (daily)
  red_flag   a high-severity red flag appeared                                     (daily)
  earnings   earnings report today or on the next trading day                      (daily)
  news       a new headline matching lawsuit/probe/downgrade-type words            (hourly)
  cap        a holding is near (90% of) or over your per-stock cap
Plus one daily summary after the last market closes.

Free data is ~15-20 min delayed: these are alerts, not day trading. The app never trades.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import logging
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from logging.handlers import RotatingFileHandler
from pathlib import Path

from oivey import market_hours as mh
from oivey.analysis.red_flags import NEGATIVE_WORDS
from oivey.data.providers.base import ProviderError, Quote, utcnow
from oivey.data.service import MarketData, build_market_data
from oivey.data.store import _iso, _parse_ts
from oivey.journal import JournalError, get_float_setting, set_user_setting, settings_markdown, stop_prices, watchlist
from oivey.notify import Notifier, NotifyError, TelegramNotifier, build_notifiers
from oivey.portfolio import Position, portfolio_view, positions
from oivey.strategies.analyze import DISCLAIMER, analyze_stock

log = logging.getLogger("oivey.watcher")

INDEX_NAME = {"TASE": "TA-125", "US": "S&P 500"}
NEAR_CAP = 0.9  # "near the cap" = 90% of it
PENDING_MAX_AGE = dt.timedelta(hours=6)  # undelivered alerts older than this are dropped, not sent late
SUMMARY_WINDOW = dt.timedelta(hours=3)  # send the summary within 3h of the last close, never at 3am
NEWS_MAX_AGE = dt.timedelta(hours=36)
CHECK_ERRORS = (ProviderError, JournalError, ValueError, KeyError, ZeroDivisionError)

LAST_RUN_MARK = "watcher:last_run"


@dataclass
class Alert:
    key: str  # dedupe key: the same situation never alerts twice
    ticker: str | None
    trigger: str
    text: str


@dataclass
class Watched:
    ticker: str
    market: str
    position: Position | None
    on_watchlist: bool


@dataclass
class Config:
    move_pct: float
    stop_pct: float
    score_drop: float
    stops: dict[str, float]

    @classmethod
    def load(cls, store) -> Config:
        return cls(
            move_pct=get_float_setting(store, "move_alert_pct"),
            stop_pct=get_float_setting(store, "stop_loss_pct"),
            score_drop=get_float_setting(store, "score_drop_points"),
            stops=stop_prices(store),
        )


@dataclass
class RunReport:
    now: dt.datetime
    markets: list[str] = field(default_factory=list)
    checked: list[str] = field(default_factory=list)
    new_alerts: list[Alert] = field(default_factory=list)
    sent: int = 0
    failed: int = 0
    notes: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_text(self) -> str:
        head = f"[{_il(self.now)}] {mh.status_line(self.now)}"
        if not self.markets and not self.new_alerts:
            lines = [head, "No market open for your stocks - nothing checked (silent by design)."]
        else:
            lines = [head, f"Checked {len(self.checked)} stock(s) on {', '.join(self.markets) or '-'}: "
                     f"{', '.join(self.checked) or '-'}",
                     f"New alerts: {len(self.new_alerts)} · delivered: {self.sent} · failed: {self.failed}"]
            lines += [f"  - [{a.trigger}] {a.text.splitlines()[0]}" for a in self.new_alerts]
        lines += [f"note: {n}" for n in self.notes]
        lines += [f"ERROR: {e}" for e in self.errors]
        return "\n".join(lines)


# ------------------------------------------------------------------ helpers
def _il(ts: dt.datetime) -> str:
    return ts.astimezone(mh.TZ_IL).strftime("%Y-%m-%d %H:%M Israel time")


def _src(q: Quote) -> str:
    when = f"price time {_il(q.quote_time)}" if q.quote_time else f"fetched {_il(q.fetched_at)}"
    return f"source: {q.source}, {when} (free data is ~15-20 min delayed)"


def universe(store) -> tuple[list[Watched], list[str]]:
    """Held positions + watchlist. Reads the local DB only (no network)."""
    notes: list[str] = []
    try:
        held = {p.ticker: p for p in positions(store)}
    except JournalError as exc:
        held = {}
        notes.append(f"Holdings unreadable, watching the watchlist only: {exc}")
    watch = {r["ticker"] for r in watchlist(store)}
    out = []
    for t in sorted(set(held) | watch):
        market = mh.market_of(t)
        if market is None:
            notes.append(f"{t}: only TASE (.TA) and US stocks are watched")
            continue
        out.append(Watched(t, market, held.get(t), t in watch))
    return out, notes


def market_traded_today(md: MarketData, market: str, now: dt.datetime) -> bool:
    """True if the market's index has a daily bar for today's local date. Catches holidays we
    don't hardcode (all TASE holidays, surprise US closures)."""
    day = mh.local_today(market, now)
    bars = md.get_history(mh.INDEX[market], day - dt.timedelta(days=7), day, now=now).bars
    return any(b.date == day for b in bars)


def _previous_score(store, ticker: str, before: dt.datetime, method: str = "cards-v1") -> tuple[float, str] | None:
    """Last overall score from before today, scored the SAME way (cards only vs cards+crisis),
    so a change of method never looks like the stock getting worse."""
    row = store.conn.execute(
        "SELECT score, computed_at FROM scores WHERE ticker=? AND strategy_id='overall' AND score IS NOT NULL "
        "AND computed_at < ? AND COALESCE(json_extract(details_json, '$.method'), 'cards-v1') = ? "
        "ORDER BY computed_at DESC LIMIT 1",
        (ticker, _iso(before), method),
    ).fetchone()
    return (row[0], row[1][:10]) if row else None


# ----------------------------------------------------------------- triggers
def check_live(md: MarketData, w: Watched, cfg: Config, day: dt.date, idx: Quote | None, now: dt.datetime) -> list[Alert]:
    """Every run: big move today, stop-loss."""
    q = md.get_quote(w.ticker, now=now)
    out: list[Alert] = []
    if q.change_pct is not None and cfg.move_pct > 0:
        level = int(abs(q.change_pct) // cfg.move_pct)
        if level >= 1:
            up = q.change_pct > 0
            rel = ""
            if idx is not None and idx.change_pct is not None:
                rel = (f"\n{INDEX_NAME[w.market]} {idx.change_pct:+.1f}% today, so the stock did "
                       f"{q.change_pct - idx.change_pct:+.1f} pts vs the market.")
            prev = f" (prev close {q.previous_close:.2f})" if q.previous_close else ""
            out.append(Alert(
                key=f"move:{w.ticker}:{day}:{'up' if up else 'down'}:{level}", ticker=w.ticker, trigger="move",
                text=f"{'📈' if up else '📉'} {w.ticker} {q.change_pct:+.1f}% today: {q.price:.2f} {q.currency}{prev}"
                     f"{rel}\nAlert level {'+' if up else '-'}{cfg.move_pct * level:g}% · {_src(q)}",
            ))
    pos = w.position
    if pos is not None and (pos.currency == q.currency or q.currency is None):
        if w.ticker in cfg.stops:
            stop, how = cfg.stops[w.ticker], "your stop price"
        elif cfg.stop_pct > 0:
            stop, how = pos.avg_cost * (1 - cfg.stop_pct / 100), f"{cfg.stop_pct:g}% below your average cost {pos.avg_cost:.2f}"
        else:
            stop = None
        if stop is not None and q.price <= stop:
            out.append(Alert(
                key=f"stop:{w.ticker}:{day}", ticker=w.ticker, trigger="stop_loss",
                text=f"🛑 {w.ticker} hit your stop-loss: {q.price:.2f} {q.currency} <= {stop:.2f} ({how}).\n"
                     f"The app never sells - you decide in your broker, then log it.\n{_src(q)}",
            ))
    return out


def check_daily(md: MarketData, w: Watched, cfg: Config, day: dt.date, now: dt.datetime, save: bool = True) -> list[Alert]:
    """Once a day per stock: strategy score drop, new high red flags, earnings soon."""
    store = md.store
    out: list[Alert] = []
    local_midnight = dt.datetime.combine(day, dt.time(0), mh.TZ[w.market])
    a = analyze_stock(md, w.ticker, save=save)  # saves with computed_at=now, after local midnight
    prev = _previous_score(store, w.ticker, before=local_midnight, method=getattr(a, "score_method", "cards-v1"))
    if prev is not None and a.overall_score is not None and prev[0] - a.overall_score >= cfg.score_drop:
        out.append(Alert(
            key=f"score:{w.ticker}:{day}", ticker=w.ticker, trigger="score_drop",
            text=f"📊 {w.ticker} overall score {prev[0]:.0f} -> {a.overall_score:.0f} "
                 f"({a.overall_score - prev[0]:+.0f}) since {prev[1]}.\n"
                 f"Cards passing now: {', '.join(a.passes) or 'none'}. Ask Claude to analyze {w.ticker} for the why.\n"
                 f"source: {a.price_source}",
        ))
    for f in a.red_flags.flags:
        if f.severity == "high":
            out.append(Alert(
                key=f"redflag:{w.ticker}:{f.id}:{day:%Y-%m}", ticker=w.ticker, trigger="red_flag",
                text=f"🚩 {w.ticker} red flag: {f.title} - {f.detail}\nLayer 2 FAILS for this stock now. (source: {f.source})",
            ))
    try:
        dates = md.get_earnings_dates(w.ticker)
    except ProviderError as exc:
        log.info("no earnings dates for %s: %s", w.ticker, exc)
        dates = []
    nxt = mh.next_session_day(w.market, day)
    soon = [d for d in dates if day <= d <= nxt]
    if soon:  # Yahoo sometimes gives a 2-day estimate range: one alert per report, not per date
        d = soon[0]
        when = "TODAY" if d == day else f"on {d:%a %d %b}"
        out.append(Alert(
            key=f"earnings:{w.ticker}:{min(dates)}", ticker=w.ticker, trigger="earnings",
            text=f"📅 {w.ticker} reports earnings {when}. Expect a bigger move than usual.\n"
                 f"source: Yahoo calendar, fetched {_il(now)}",
        ))
    return out


def check_news(md: MarketData, w: Watched, now: dt.datetime) -> list[Alert]:
    """Hourly: new headlines with lawsuit/probe/downgrade-type words (keyword match only)."""
    out: list[Alert] = []
    for h in md.get_company_news(w.ticker, days=2, now=now):
        if now - h.published_at > NEWS_MAX_AGE:
            continue
        low = h.headline.lower()
        word = next((x for x in NEGATIVE_WORDS if x in low), None)
        if word is None:
            continue
        ident = hashlib.sha1((h.url or h.headline).encode()).hexdigest()[:16]
        out.append(Alert(
            key=f"news:{w.ticker}:{ident}", ticker=w.ticker, trigger="news",
            text=f"📰 {w.ticker} headline matches '{word}': {h.headline}\n"
                 f"{h.news_source or h.source}, {_il(h.published_at)}. Keyword match only - read it before reacting."
                 + (f"\n{h.url}" if h.url else ""),
        ))
    return out


def check_caps(md: MarketData, active: list[str], now: dt.datetime) -> list[Alert]:
    view = portfolio_view(md, md.store, now=now)
    out: list[Alert] = []
    for h in view.holdings:
        market = mh.market_of(h.ticker)
        if h.weight_pct is None or market not in active or h.core:
            continue  # core index funds are exempt from the per-stock cap
        day = mh.local_today(market, now)
        basis = f"weights from {h.price_source}" + (f", USD/ILS {view.fx_source}" if view.fx_source else "")
        if h.weight_pct >= view.cap_pct:
            out.append(Alert(
                key=f"cap_over:{h.ticker}:{day}", ticker=h.ticker, trigger="cap",
                text=f"⚖️ {h.ticker} is {h.weight_pct:.1f}% of your portfolio - OVER your {view.cap_pct:g}% cap.\n"
                     f"The cap is your own rule; trimming is your call. ({basis}; counts only what you logged)",
            ))
        elif h.weight_pct >= NEAR_CAP * view.cap_pct:
            out.append(Alert(
                key=f"cap_near:{h.ticker}:{day}", ticker=h.ticker, trigger="cap",
                text=f"⚖️ {h.ticker} is {h.weight_pct:.1f}% of your portfolio - near your {view.cap_pct:g}% cap.\n"
                     f"({basis}; counts only what you logged)",
            ))
    return out


# ------------------------------------------------------------------ summary
def summary_due(now: dt.datetime) -> bool:
    """After the last session of the day closed (+ delay grace), within SUMMARY_WINDOW."""
    if mh.open_markets(now):
        return False
    sessions = [mh.todays_session(m, now) for m in mh.MARKETS]
    if any(s is not None and now < s.open for s in sessions):
        return False  # e.g. Friday afternoon: TASE closed, US still to open
    return any(s is not None and s.close + mh.DELAY_GRACE <= now <= s.close + SUMMARY_WINDOW for s in sessions)


def build_summary(md: MarketData, now: dt.datetime) -> Alert | None:
    store = md.store
    il_day = now.astimezone(mh.TZ_IL).date()
    traded = []
    for m in mh.MARKETS:
        if mh.todays_session(m, now) is None:
            continue
        try:
            if market_traded_today(md, m, now):
                traded.append(m)
        except ProviderError as exc:
            log.warning("summary: %s index check failed: %s", m, exc)
    if not traded:
        return None  # holiday everywhere: nothing to summarize
    idx: dict[str, Quote] = {}
    parts = []
    for m in traded:
        try:
            idx[m] = md.get_quote(mh.INDEX[m], now=now)
            parts.append(f"{INDEX_NAME[m]} {idx[m].change_pct:+.1f}%" if idx[m].change_pct is not None else INDEX_NAME[m])
        except ProviderError:
            parts.append(f"{INDEX_NAME[m]} n/a")
    lines = [f"🧾 Daily summary · {il_day:%a %d %b %Y}", " · ".join(parts)]
    watched, _ = universe(store)
    weights: dict[str, float] = {}
    if any(w.position for w in watched):
        try:
            weights = {h.ticker: h.weight_pct for h in portfolio_view(md, store, now=now).holdings if h.weight_pct is not None}
        except CHECK_ERRORS as exc:
            log.warning("summary: portfolio view failed: %s", exc)
    for label, group in (("Holdings", [w for w in watched if w.position]), ("Watchlist", [w for w in watched if not w.position])):
        rows = []
        for w in group:
            if w.market not in traded:
                continue
            try:
                q = md.get_quote(w.ticker, now=now)
            except ProviderError:
                rows.append(f"  {w.ticker}: no quote")
                continue
            row = f"  {w.ticker} {q.change_pct:+.1f}%" if q.change_pct is not None else f"  {w.ticker} {q.price:.2f}"
            i = idx.get(w.market)
            if q.change_pct is not None and i is not None and i.change_pct is not None:
                row += f" ({q.change_pct - i.change_pct:+.1f} vs {INDEX_NAME[w.market]})"
            if w.ticker in weights:
                row += f" · {weights[w.ticker]:.1f}% of portfolio"
            rows.append(row)
        if rows:
            lines += [f"{label}:"] + rows
    start = dt.datetime.combine(il_day, dt.time(0), mh.TZ_IL)
    counts = Counter(a["trigger"] for a in store.alerts_since(start) if a["trigger"] not in ("summary", "test"))
    lines.append("Alerts today: " + (", ".join(f"{n} {t}" for t, n in counts.items()) if counts else "none"))
    lines.append(f"source: yahoo closing quotes, {_il(now)}. {DISCLAIMER}")
    return Alert(key=f"summary:{il_day}", ticker=None, trigger="summary", text="\n".join(lines))


# ----------------------------------------------------------------- delivery
def deliver(store, notifiers: list[Notifier], now: dt.datetime) -> tuple[int, int, list[str]]:
    """Send queued alerts. Failed ones stay queued and are retried next run (for 6h)."""
    sent = failed = 0
    errors: list[str] = []
    for a in store.pending_alerts():
        if now - _parse_ts(a["created_at"]) > PENDING_MAX_AGE:
            store.mark_alert(a["id"], "expired", now, a["last_error"])
            continue
        if not notifiers:
            store.mark_alert(a["id"], "none", now)  # kept in the journal; no channel configured
            continue
        ok, errs = [], []
        for n in notifiers:
            try:
                n.send(a["message"])
                ok.append(n.name)
            except NotifyError as exc:
                errs.append(f"{n.name}: {exc}")
        if ok:
            store.mark_alert(a["id"], ",".join(ok), now, "; ".join(errs) or None)
            sent += 1
        else:
            store.mark_alert(a["id"], None, now, "; ".join(errs))
            failed += 1
        errors += errs
    return sent, failed, sorted(set(errors))


# ----------------------------------------------------------------- one run
def run_once(
    md: MarketData,
    notifiers: list[Notifier],
    now: dt.datetime | None = None,
    force: bool = False,
    dry_run: bool = False,
    force_summary: bool = False,
) -> RunReport:
    """One watcher pass. Outside market hours it touches nothing but the local DB (and, right
    after the close, builds the daily summary)."""
    now = now or utcnow()
    store = md.store
    report = RunReport(now)
    alerts: list[Alert] = []
    markets = list(mh.MARKETS) if force else mh.open_markets(now)
    if markets:
        cfg = Config.load(store)
        watched, notes = universe(store)
        report.notes += notes
        if not watched:
            report.notes.append("Nothing to watch: add stocks with oivey_watchlist or log a trade.")
        active = []
        for m in markets:
            if not any(w.market == m for w in watched):
                continue
            if force:
                active.append(m)
                continue
            try:
                traded = market_traded_today(md, m, now)
            except ProviderError as exc:
                report.errors.append(f"{m}: index check failed, skipping this run: {exc}")
                continue
            if traded:
                active.append(m)
            else:
                report.notes.append(f"{m} is inside its hours but {mh.INDEX[m]} has no bar for today "
                                    "(holiday, or the first minutes of the session) - staying quiet.")
        report.markets = active
        idx: dict[str, Quote] = {}
        for m in active:
            try:
                idx[m] = md.get_quote(mh.INDEX[m], now=now)
            except ProviderError as exc:
                report.notes.append(f"No {INDEX_NAME[m]} quote: {exc}")
        for w in watched:
            if w.market not in active:
                continue
            day = mh.local_today(w.market, now)
            report.checked.append(w.ticker)
            try:
                alerts += check_live(md, w, cfg, day, idx.get(w.market), now)
            except CHECK_ERRORS as exc:
                report.errors.append(f"{w.ticker}: {exc}")
            daily_key = f"daily:{w.ticker}:{day}"
            if not store.has_mark(daily_key):
                try:
                    alerts += check_daily(md, w, cfg, day, now, save=not dry_run)
                    if not dry_run:
                        store.set_mark(daily_key, now)  # only on success, so a failure is retried next run
                except CHECK_ERRORS as exc:
                    report.errors.append(f"{w.ticker} daily check: {exc}")
            news_key = f"news:{w.ticker}:{now.astimezone(dt.timezone.utc):%Y-%m-%dT%H}"
            if not store.has_mark(news_key):
                try:
                    alerts += check_news(md, w, now)
                    if not dry_run:
                        store.set_mark(news_key, now)
                except CHECK_ERRORS as exc:
                    report.notes.append(f"{w.ticker} news: {exc}")
        if any(w.position and w.market in active for w in watched):
            try:
                alerts += check_caps(md, active, now)
            except CHECK_ERRORS as exc:
                report.errors.append(f"cap check: {exc}")
    if force_summary or summary_due(now):
        il_day = now.astimezone(mh.TZ_IL).date()
        skip = store.alert_exists(f"summary:{il_day}") or store.has_mark(f"summary-none:{il_day}")
        if force_summary or not skip:
            try:
                s = build_summary(md, now)
                if s is not None:
                    if force_summary:
                        s.key += f":manual:{now:%H%M%S}"
                    alerts.append(s)
                elif not dry_run:
                    store.set_mark(f"summary-none:{il_day}", now)  # holiday everywhere: don't re-check all evening
            except CHECK_ERRORS as exc:
                report.errors.append(f"summary: {exc}")
    for a in alerts:
        if dry_run:
            if not store.alert_exists(a.key):
                report.new_alerts.append(a)
        elif store.add_alert(a.key, a.ticker, a.trigger, a.text, now):
            report.new_alerts.append(a)
    if not dry_run:
        report.sent, report.failed, errs = deliver(store, notifiers, now)
        report.errors += errs
        store.set_mark(LAST_RUN_MARK, now)  # the dashboard shows "last check"
    return report


def send_test_alert(md: MarketData, notifiers: list[Notifier], now: dt.datetime | None = None) -> RunReport:
    """A forced trigger through the real queue + delivery path (step 4's 'done' check)."""
    now = now or utcnow()
    report = RunReport(now, markets=["test"])
    text = (f"✅ Oi Vey watcher test - forced trigger at {_il(now)}.\n"
            f"If you see this, alerts reach you. Real alerts only come during market hours.\n"
            f"Markets now: {mh.status_line(now)}\n{DISCLAIMER}")
    a = Alert(key=f"test:{now.isoformat()}", ticker=None, trigger="test", text=text)
    if md.store.add_alert(a.key, None, a.trigger, a.text, now):
        report.new_alerts.append(a)
    report.sent, report.failed, report.errors = deliver(md.store, notifiers, now)
    if not notifiers:
        report.errors.append("No alert channel configured - the test was only written to the local journal.")
    return report


# -------------------------------------------------------------------- CLI
def _setup_logging(log_file: Path, verbose: bool) -> None:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [RotatingFileHandler(log_file, maxBytes=1_000_000, backupCount=3, encoding="utf-8")]
    if sys.stderr is not None:  # pythonw (Task Scheduler) has no console
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, handlers=handlers,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s", force=True)
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)  # it logs a scary line per empty fetch


def _print(text: str) -> None:
    if sys.stdout is not None:
        print(text, flush=True)


def main(argv: list[str] | None = None) -> int:
    from oivey.config import load_settings

    ap = argparse.ArgumentParser(
        prog="oivey-watch",
        description="Watch your holdings + watchlist during market hours and alert on Telegram. "
                    "Silent outside market hours. Never trades. Not financial advice.",
    )
    ap.add_argument("--loop", action="store_true", help="keep running (instead of Task Scheduler)")
    ap.add_argument("--every", type=int, default=300, help="seconds between checks with --loop (min 60)")
    ap.add_argument("--force", action="store_true", help="check now even if markets are closed (testing)")
    ap.add_argument("--dry-run", action="store_true", help="show what would alert; send and store nothing")
    ap.add_argument("--test-alert", action="store_true", help="send a forced test alert to Telegram / desktop")
    ap.add_argument("--summary", action="store_true", help="build and send today's summary now")
    ap.add_argument("--find-chat-id", action="store_true", help="show chats that messaged your bot (setup)")
    ap.add_argument("--status", action="store_true", help="markets, what's watched, settings, recent alerts")
    ap.add_argument("--set", metavar="KEY=VALUE", action="append", default=[],
                    help="change a setting, e.g. --set move_alert_pct=4 --set stop_loss:TEVA.TA=110")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    if sys.stdout is not None and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # Windows consoles choke on emoji otherwise

    settings = load_settings()
    _setup_logging(Path(settings.db_path).parent / "watcher.log", args.verbose)
    md = build_market_data(settings)
    notifiers, notes = build_notifiers(settings)
    try:
        if args.set:
            for item in args.set:
                key, sep, value = item.partition("=")
                if not sep:
                    _print(f"--set needs KEY=VALUE, got '{item}'")
                    return 2
                _print(set_user_setting(md.store, key, value))
            return 0
        if args.find_chat_id:
            tg = next((n for n in notifiers if isinstance(n, TelegramNotifier)), None)
            if tg is None:
                _print("Put TELEGRAM_BOT_TOKEN in .env first (from @BotFather).")
                return 2
            chats = tg.find_chats()
            if not chats:
                _print("No messages yet. Open your bot in Telegram, press Start / send 'hi', then run this again.")
                return 1
            for c in chats:
                _print(f"TELEGRAM_CHAT_ID={c['id']}    ({c['type']}: {c['name']})")
            _print("Copy the line for your own chat into .env.")
            return 0
        if args.status:
            now = utcnow()
            watched, unotes = universe(md.store)
            _print(f"Markets: {mh.status_line(now)}")
            _print("Watching: " + (", ".join(f"{w.ticker}{' (held)' if w.position else ''}" for w in watched) or "nothing yet"))
            for n in notes + unotes:
                _print(f"note: {n}")
            _print(settings_markdown(md.store))
            _print("Recent alerts:")
            for a in md.store.recent_alerts(10):
                _print(f"  {a['created_at'][:16]} [{a['trigger']}] {a['message'].splitlines()[0]} -> {a['sent_via'] or 'pending'}")
            return 0
        if args.test_alert:
            report = send_test_alert(md, notifiers)
            _print(report.to_text())
            return 0 if report.sent else 1

        def one() -> RunReport:
            report = run_once(md, notifiers, force=args.force, dry_run=args.dry_run, force_summary=args.summary)
            text = report.to_text()
            (log.warning if report.errors else log.info)(text.replace("\n", " | "))
            _print(text)
            if args.dry_run:
                for a in report.new_alerts:
                    _print("\n--- would send ---\n" + a.text)
            return report

        for n in notes:
            log.info(n)
        if not args.loop:
            return 1 if one().errors else 0
        every = max(60, args.every)
        _print(f"Watching every {every}s. Ctrl+C to stop.")
        while True:
            try:
                one()
            except Exception:  # keep the loop alive; the next pass may work
                log.exception("watcher pass crashed")
            time.sleep(every)
    except (JournalError, NotifyError) as exc:
        _print(f"Error: {exc}")
        return 2
    except KeyboardInterrupt:
        return 0
    finally:
        md.store.close()


if __name__ == "__main__":
    sys.exit(main())
