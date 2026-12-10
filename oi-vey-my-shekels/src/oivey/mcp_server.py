"""oivey_mcp - Oi Vey My Shekels for Claude Desktop (stdio).

Research + discipline only. NOT financial advice. There is NO tool that trades or moves money:
the flow ends at a decision in the journal; the user places orders himself in his broker and
logs them with oivey_log_trade.

Run:  python -m oivey.mcp_server     (Claude Desktop starts it for you - see README)
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import threading
from collections.abc import Callable
from typing import Annotated, Literal, TypeVar

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from oivey.analysis.benchmark import compare
from oivey.analysis.explain import explain_move
from oivey.analysis.snapshot import benchmark_for
from oivey.data.providers.base import ProviderError
from oivey.data.service import MarketData, build_market_data, normalize_ticker
from oivey import market_hours
from oivey.journal import (
    JournalError, create_pick, decide, decision_history, list_picks, set_user_setting, settings_markdown,
    watch_add, watch_remove, watchlist,
)
from oivey.analysis.crisis import load_crisis_card
from oivey.money_health import behavior
from oivey.money_health.gate import (
    gate_block_message, gate_status, parse_quiz, quiz_markdown, save_answers,
)
from oivey.money_health.guardrails import limit_check, trade_cost
from oivey.money_health.knowledge import sources_markdown
from oivey.money_health.scoreboard import scoreboard
from oivey.portfolio import log_trade, portfolio_view
from oivey.strategies.analyze import DISCLAIMER, analyze_stock, sync_cards
from oivey.strategies.cards import ALL_CARDS

log = logging.getLogger("oivey_mcp")
T = TypeVar("T")

INSTRUCTIONS = (
    "Oi Vey My Shekels: a personal investing RESEARCH and DISCIPLINE tool for one user in Israel. "
    "Not financial advice. It never trades: there is no order tool. Always show the source and date "
    "of numbers, compare against the index (TA-125 for .TA stocks, S&P 500 otherwise), and describe "
    "events that line up with price moves as 'happened at the same time', never as the cause. "
    "TASE tickers end in .TA and prices are in shekels (ILS)."
)

Ticker = Annotated[str, Field(min_length=1, max_length=20, description="Yahoo ticker, e.g. 'AAPL' or 'TEVA.TA' (TASE needs .TA)")]
Fmt = Annotated[Literal["markdown", "json"], Field(description="'markdown' for people (default), 'json' for exact numbers")]

READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True)
READ_LOCAL = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
JOURNAL = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)


class _State:
    """Lazily built MarketData + one lock: SQLite and the caches are used from worker threads."""

    def __init__(self, factory: Callable[[], MarketData]) -> None:
        self._factory = factory
        self._md: MarketData | None = None
        self.lock = threading.RLock()

    @property
    def md(self) -> MarketData:
        if self._md is None:
            self._md = self._factory()
            sync_cards(self._md.store)
        return self._md

    def run(self, fn: Callable[[MarketData], T]) -> T:
        with self.lock:
            try:
                return fn(self.md)
            except (ProviderError, JournalError, ValueError) as exc:
                raise ToolError(str(exc)) from exc


def create_server(factory: Callable[[], MarketData] = build_market_data) -> MCPServer:
    state = _State(factory)
    mcp = MCPServer("oivey_mcp", instructions=INSTRUCTIONS)

    # ------------------------------------------------------------ read-only
    @mcp.tool(name="oivey_get_quote", title="Get a delayed quote", annotations=READ)
    def get_quote(ticker: Ticker) -> str:
        """Latest price for a stock (free data, typically 15-20 min delayed). Returns price, currency,
        change vs previous close, source and fetch time. TASE prices are in shekels. Not financial advice."""
        q = state.run(lambda md: md.get_quote(ticker))
        chg = f", {q.change_pct:+.2f}% vs prev close" if q.change_pct is not None else ""
        when = f", exchange time {q.quote_time:%Y-%m-%d %H:%M} UTC" if q.quote_time else ""
        return f"{q.ticker}: {q.price:.2f} {q.currency}{chg}. Source: {q.source}, fetched {q.fetched_at:%Y-%m-%d %H:%M} UTC{when}. Delayed data."

    @mcp.tool(name="oivey_analyze_stock", title="Analyze and double-check a stock", annotations=READ)
    def analyze(ticker: Ticker, response_format: Fmt = "markdown") -> str:
        """Full check of one stock: Layer 1 (scores vs all 10 strategy cards, each rule with its number
        and source), Layer 2 (independent red-flag scan: debt, earnings, dilution, cash flow, one-off
        profits, news), the crisis report card (each big sell-off since 2007: drop vs the index, time
        back to the old high, came back stronger or stayed broken), and performance vs the index over
        1m-5y. Overall 0-100 = 85% strategy cards + 15% crisis card. Ends with whether it may be proposed
        as a pick (both layers must pass). First call can take ~10-30 s (20 years of prices, then cached).
        Saves the scores for tracking. Not financial advice."""
        a = state.run(lambda md: analyze_stock(md, ticker))
        if response_format == "json":
            data = a.model_dump(mode="json", exclude={"red_flags": {"headlines"}})
            data.update(layer1_passed=a.layer1_passed, layer2_passed=a.layer2_passed, eligible_for_pick=a.eligible_for_pick)
            return json.dumps(data)
        return a.to_markdown()

    @mcp.tool(name="oivey_compare_vs_benchmark", title="Compare vs the index", annotations=READ)
    def compare_vs_benchmark(ticker: Ticker) -> str:
        """Stock vs just holding the index (TA-125 for .TA, S&P 500 otherwise) over 1m, 3m, 1y, 3y, 5y.
        Price return on both sides, dividends excluded. Not financial advice."""
        def go(md: MarketData) -> str:
            t = normalize_ticker(ticker)
            start = dt.date.today() - dt.timedelta(days=5 * 365 + 30)
            bench = benchmark_for(t)
            c = compare(t, md.get_history(t, start).bars, bench, md.get_history(bench, start).bars)
            rows = [f"| {p.period} | {_pct(p.stock_return)} | {_pct(p.benchmark_return)} | {_pct(p.excess)} |" for p in c.periods]
            won, known = c.beat_count()
            return "\n".join([f"{t} vs {bench} ({c.basis}); beat the index in {won} of {known} periods",
                              "| period | stock | index | difference |", "|---|---|---|---|", *rows, f"Source: {c.source}"])
        return state.run(go)

    @mcp.tool(name="oivey_explain_move", title="Explain a price move (events that overlapped)", annotations=READ)
    def explain(
        ticker: Ticker,
        date: Annotated[str | None, Field(pattern=r"^\d{4}-\d{2}-\d{2}$",
                                          description="Day to explain, YYYY-MM-DD. Omit to list the biggest unusual moves of the last 12 months.")] = None,
        response_format: Fmt = "markdown",
    ) -> str:
        """Why might a stock have jumped or dropped? Measures the move vs the index (abnormal return =
        stock - index; unusual = 3x its normal swing), then lists what HAPPENED AT THE SAME TIME, in this
        order: company events (earnings with EPS surprise, splits, dividends), whether the whole market
        moved, world events from the curated timeline (wars, crises, rate decisions, elections), and news
        headlines from GDELT (last ~12 months only; it allows 1 request per 5 s, so this can take ~15 s).
        Overlap is NOT cause: present matches as 'happened at the same time', never as the reason.
        Not financial advice."""
        day = None
        if date:
            try:
                day = dt.date.fromisoformat(date)
            except ValueError:
                raise ToolError(f"'{date}' is not a real date. Use YYYY-MM-DD, e.g. 2023-10-09.") from None
            if day > dt.date.today():
                raise ToolError("That date is in the future - nothing to explain yet.")
        r = state.run(lambda md: explain_move(md, ticker, day))
        return r.model_dump_json() if response_format == "json" else r.to_markdown()

    @mcp.tool(name="oivey_list_strategies", title="List strategy cards", annotations=READ_LOCAL)
    def list_strategies(response_format: Fmt = "markdown") -> str:
        """The 10 strategy cards: idea, rules (core rules marked), evidence with links and strength,
        when each fails, and how we adapted it. Use to explain WHY a stock passed or failed."""
        if response_format == "json":
            return json.dumps([c.model_dump(mode="json") for c in ALL_CARDS])
        out = []
        for c in ALL_CARDS:
            out.append(f"## {c.name} [{c.evidence_strength} evidence] (id: {c.id})\n{c.core_idea}\nSource: {c.source_book}")
            out += [f"- rule{' [core]' if r.required else ''}: {r.label}" for r in c.rules]
            out += [f"- evidence: {e.claim} - {e.source} {e.url}" for e in c.evidence]
            out.append(f"- fails when: {c.when_it_fails}")
            out += [f"- adaptation: {a}" for a in c.adaptations]
        return "\n".join(out)

    @mcp.tool(name="oivey_list_picks", title="List picks", annotations=READ_LOCAL)
    def picks(
        status: Annotated[Literal["open", "pending", "waiting", "approved", "rejected", "all"],
                          Field(description="'open' = pending + waiting (default)")] = "open",
        response_format: Fmt = "markdown",
    ) -> str:
        """Picks in the journal as approval cards (score, why, red flags, suggested max size, cooling-off).
        'open' shows the ones waiting for the user's decision."""
        def go(md: MarketData) -> str:
            gate = gate_status(md.store)
            if not gate.passed and status in ("open", "pending", "waiting"):
                return gate_block_message(gate) + "\n\n(Your decided picks stay visible: status 'approved', 'rejected' or 'all'.)"
            ps = list_picks(md.store, status)
            if response_format == "json":
                return json.dumps([p.model_dump(mode="json") for p in ps])
            return "\n\n".join(p.to_markdown() for p in ps) or f"No {status} picks. Analyze a stock, then oivey_create_pick."
        return state.run(go)

    @mcp.tool(name="oivey_portfolio", title="Portfolio view", annotations=READ)
    def portfolio(response_format: Fmt = "markdown") -> str:
        """Holdings from the user's logged trades: shares, average cost, last close, value in ILS, weight
        vs the per-stock cap (default 8%), P/L, and return since first buy vs the index over the same dates."""
        v = state.run(lambda md: portfolio_view(md, md.store))
        return v.model_dump_json() if response_format == "json" else v.to_markdown()

    # ----------------------------------------------------- journaling only
    @mcp.tool(name="oivey_create_pick", title="Propose a stock for approval", annotations=JOURNAL)
    def create_pick_tool(ticker: Ticker) -> str:
        """Run the full analysis and, ONLY if both layers pass (a strategy card passes AND no high red
        flag), add a PENDING pick to the journal for the user to approve/reject/wait. Returns the approval
        card. Writes to the local journal only - it never buys anything. Not financial advice."""
        def go(md: MarketData) -> str:
            a = analyze_stock(md, ticker)
            p, created = create_pick(md.store, a)
            head = "New pick added to the journal." if created else "This stock already has an open pick:"
            return f"{head}\n\n{p.to_markdown()}\n\n_{DISCLAIMER}_"
        return state.run(go)

    @mcp.tool(name="oivey_log_decision", title="Approve / reject / wait on a pick", annotations=JOURNAL)
    def log_decision(
        pick_id: Annotated[int, Field(ge=1, description="Pick number from oivey_list_picks")],
        decision: Annotated[Literal["approve", "reject", "wait"], Field(description="'wait' = 24h cooling-off")],
        reason: Annotated[str, Field(min_length=3, max_length=1000, description="The user's own reason, in their words")],
    ) -> str:
        """Record the USER's decision on a pick with their reason (decision journal). Only call this when
        the user has explicitly told you their decision - never decide for them. 'approve' does NOT buy:
        the user places the order in his broker and then logs it with oivey_log_trade. Behavior guard:
        approving right after the stock spiked turns into a forced 24h wait and shows the crisis card.
        Approving needs the Money Health gate to pass."""
        def go(md: MarketData) -> str:
            guard, extra = None, ""
            if decision == "approve":
                from oivey.journal import get_pick

                ticker_ = get_pick(md.store, pick_id).ticker
                try:
                    guard = behavior.check_move(md, ticker_, "buy")
                except ProviderError as exc:
                    extra = f"\n(Behavior guard couldn't check recent prices: {exc})"
            p = decide(md.store, pick_id, decision, reason, guard=guard)
            if decision == "approve" and p.status == "waiting" and guard is not None and guard.triggered:
                crisis = ""
                try:
                    crisis = "\n\nBefore you decide again, look at how it behaved in past crises:\n" + \
                        load_crisis_card(md, p.ticker).to_markdown()
                except ProviderError:
                    pass
                return (f"NOT approved yet - behavior guard. {guard.reason}\nA 24h cooling-off started "
                        f"(until {p.wait_until:%Y-%m-%d %H:%M} UTC). After it, approve again if you still want it."
                        f"\nsource: {guard.source}{crisis}\n\n{p.to_markdown()}")
            hist = decision_history(md.store, pick_id)
            tail = {
                "approve": "Approved in the journal. Nothing was bought. If you buy in your broker, log it with oivey_log_trade.",
                "reject": "Rejected and journaled. The scoreboard will track how it does anyway - to test your gut.",
                "wait": "Cooling off for 24h. Look at it again tomorrow.",
            }[decision]
            return f"{p.to_markdown()}\n\nDecision history: {len(hist)} entr{'y' if len(hist) == 1 else 'ies'}. {tail}{extra}"
        return state.run(go)

    @mcp.tool(name="oivey_log_trade", title="Log a trade you made in your broker", annotations=JOURNAL)
    def log_trade_tool(
        ticker: Ticker,
        side: Annotated[Literal["buy", "sell"], Field(description="What the user did in his broker")],
        shares: Annotated[float, Field(gt=0, description="Number of shares")],
        price: Annotated[float, Field(gt=0, description="Price per share in the main currency: ILS for .TA (NOT agorot), USD for US")],
        fees: Annotated[float, Field(ge=0, description="Broker fees paid, same currency")] = 0.0,
        traded_on: Annotated[str | None, Field(description="Trade date YYYY-MM-DD; default today")] = None,
        note: Annotated[str | None, Field(max_length=500)] = None,
    ) -> str:
        """Record a trade the USER ALREADY PLACED himself in his broker ('bought 10 TEVA.TA at 126.5').
        This only writes to the local log; it does not trade. Rejects TASE prices that look like agorot."""
        def go(md: MarketData) -> str:
            t = normalize_ticker(ticker)
            when = None
            if traded_on:
                try:
                    when = dt.datetime.combine(dt.date.fromisoformat(traded_on), dt.time(12), tzinfo=dt.timezone.utc)
                except ValueError:
                    raise ToolError("traded_on must look like 2026-12-10.") from None
            last = None
            try:
                bars = md.get_history(t, dt.date.today() - dt.timedelta(days=10)).bars
                last = bars[-1].close if bars else None
            except ProviderError:
                pass  # logging must work offline; the agorot check just gets skipped
            tid = log_trade(md.store, t, side, shares, price, fees=fees, traded_at=when, note=note, last_close=last)
            warn = ""
            until = behavior.cooloff_until(md.store, t, side)
            if until:
                warn = (f"Heads-up: this {side} was during your cooling-off for {t} (until {until:%Y-%m-%d %H:%M} UTC). "
                        "Logged anyway - the journal records what really happened. The scoreboard will show how it went.\n\n")
            return warn + f"Logged trade #{tid}: {side} {shares:g} {t} at {price:g} (fees {fees:g}). Nothing was traded by the app.\n\n" + \
                portfolio_view(md, md.store).to_markdown()
        return state.run(go)

    @mcp.tool(name="oivey_watchlist", title="Watchlist", annotations=JOURNAL)
    def watchlist_tool(
        action: Annotated[Literal["list", "add", "remove"], Field(description="'list' (default) changes nothing")] = "list",
        ticker: Annotated[str | None, Field(max_length=20, description="Needed for add/remove")] = None,
        note: Annotated[str | None, Field(max_length=300, description="Why you're watching it")] = None,
    ) -> str:
        """Show, add to, or remove from the watchlist the background watcher will monitor."""
        def go(md: MarketData) -> str:
            if action != "list":
                if not ticker:
                    raise ToolError(f"Give a ticker to {action}.")
                t = normalize_ticker(ticker)
                if action == "add":
                    msg = f"Added {t}." if watch_add(md.store, t, note) else f"{t} was already on the watchlist."
                else:
                    msg = f"Removed {t}." if watch_remove(md.store, t) else f"{t} wasn't on the watchlist."
            else:
                msg = ""
            rows = watchlist(md.store)
            body = "\n".join(f"- {r['ticker']}" + (f": {r['note']}" if r["note"] else "") for r in rows) or "(empty)"
            return f"{msg}\nWatchlist:\n{body}".strip()
        return state.run(go)


    @mcp.tool(name="oivey_settings", title="View / change alert settings", annotations=JOURNAL)
    def settings_tool(
        action: Annotated[Literal["list", "set"], Field(description="'list' (default) changes nothing")] = "list",
        key: Annotated[str | None, Field(max_length=40, description="e.g. 'move_alert_pct', 'max_position_pct', "
                                         "'stop_loss_pct', 'score_drop_points', or 'stop_loss:TEVA.TA'")] = None,
        value: Annotated[str | None, Field(max_length=20, description="number; for stop_loss:<TICKER> a price "
                                           "(ILS for .TA, USD for US) or 'off'")] = None,
    ) -> str:
        """Show or change the watcher's thresholds and stop-losses and the per-stock cap. Only call 'set'
        when the user asked for that change. Stop-losses only ALERT - nothing is ever sold."""
        def go(md: MarketData) -> str:
            msg = ""
            if action == "set":
                if not key or value is None:
                    raise ToolError("Give both key and value, e.g. key='move_alert_pct', value='4'.")
                msg = set_user_setting(md.store, key, value) + "\n\n"
            return msg + settings_markdown(md.store)
        return state.run(go)

    # ------------------------------------------------- step 6: money health
    @mcp.tool(name="oivey_money_health", title="Money Health gate", annotations=JOURNAL)
    def money_health(
        action: Annotated[Literal["status", "answer", "quiz", "sources"],
                          Field(description="'status' (default) shows the gate; 'answer' saves the fields given; "
                                            "'quiz' shows the 5 risk questions; 'sources' lists the rules + links")] = "status",
        monthly_expenses: Annotated[float | None, Field(ge=0, description="ILS per month")] = None,
        emergency_fund: Annotated[float | None, Field(ge=0, description="ILS kept aside for emergencies (not in stocks)")] = None,
        high_interest_debt: Annotated[float | None, Field(ge=0, description="ILS of credit card / overdraft (minus) / non-bank loans; 0 if none")] = None,
        needed_within_5y: Annotated[float | None, Field(ge=0, description="ILS of the money to invest that may be needed within 5 years; 0 if none")] = None,
        core_elsewhere: Annotated[float | None, Field(ge=0, description="ILS already in index funds / kupat gemel lehashkaa / hishtalmut")] = None,
        quiz: Annotated[str | None, Field(pattern=r"^\s*[1-4](\s*,\s*[1-4]){4}\s*$", description="5 quiz answers 1-4, e.g. '3,2,3,3,3'")] = None,
    ) -> str:
        """The first screen, before any picks: emergency fund (>= 3 months), no high-interest debt, nothing
        needed within ~5 years in stocks, and a 5-question risk quiz. If it fails it says what to fix first
        and picks stay hidden. Answers stay on the user's PC. Only save answers the user gave you.
        Sources: Investor.gov (SEC), Israel Securities Authority, Israel Tax Authority. Not financial advice."""
        def go(md: MarketData) -> str:
            if action == "quiz":
                return quiz_markdown()
            if action == "sources":
                return "Rules the app uses, with sources (checked dates - rules change, open the links):\n" + sources_markdown()
            if action == "answer":
                fields = dict(monthly_expenses=monthly_expenses, emergency_fund=emergency_fund,
                              high_interest_debt=high_interest_debt, needed_within_5y=needed_within_5y,
                              core_elsewhere=core_elsewhere, quiz=parse_quiz(quiz) if quiz else None)
                if all(v is None for v in fields.values()):
                    raise ToolError("Give at least one answer, e.g. monthly_expenses=12000.")
                save_answers(md.store, **fields)
            return gate_status(md.store).to_markdown()
        return state.run(go)

    @mcp.tool(name="oivey_check_trade", title="Pre-trade check (cost, limits, cooling-off)", annotations=JOURNAL)
    def check_trade(
        ticker: Ticker,
        side: Annotated[Literal["buy", "sell"], Field(description="What the user is THINKING of doing in his broker")],
        shares: Annotated[float, Field(gt=0)],
        price: Annotated[float, Field(gt=0, description="Expected price: ILS for .TA (not agorot), USD for US")],
    ) -> str:
        """Run BEFORE the user places an order in his broker. Shows the real cost (broker fee from his
        settings, ILS/USD conversion at Yahoo's rate, and for sells an Israeli capital-gains tax estimate
        at 25%), his limits after the trade (per-stock cap, core/satellite split), and the behavior guard:
        a buy right after a spike or a sell right after a crash starts a 24h cooling-off and shows the
        crisis report card first. It places no order - there is no order tool. Not financial advice."""
        def go(md: MarketData) -> str:
            t = normalize_ticker(ticker)
            parts = []
            gate = gate_status(md.store)
            if not gate.passed and side == "buy":
                parts.append("Money Health gate is " + gate.status + ": " + "; ".join(gate.fixes()))
            cost = trade_cost(md, md.store, t, side, shares, price)
            parts.append(cost.to_markdown())
            parts.append(limit_check(md, md.store, t, side, cost.value_ils).to_markdown())
            try:
                g = behavior.check_move(md, t, side)
            except ProviderError as exc:
                g = None
                parts.append(f"Behavior guard couldn't check recent prices: {exc}")
            if g is not None and g.triggered and behavior.cooled_off_recently(md.store, t, side):
                parts.append(f"## Behavior guard\n{g.reason} You already sat through a 24h cooling-off for this - your call.")
            elif g is not None and g.triggered:
                until = behavior.start_cooloff(md.store, t, side)
                crisis = ""
                try:
                    crisis = "\n\n" + load_crisis_card(md, t).to_markdown()
                except ProviderError:
                    pass
                parts.append(f"## Behavior guard: COOLING-OFF until {until:%Y-%m-%d %H:%M} UTC\n{g.reason}\n"
                             f"Sleep on it, look at the crisis card, then decide. (source: {g.source}){crisis}")
            elif g is not None:
                parts.append(f"## Behavior guard\nOK - {g.reason}.")
            parts.append(f"_{DISCLAIMER} You place any order yourself in your broker, then log it with oivey_log_trade._")
            return "\n\n".join(parts)
        return state.run(go)

    @mcp.tool(name="oivey_scoreboard", title="Scoreboard: approved vs rejected vs the index", annotations=READ)
    def scoreboard_tool(response_format: Fmt = "markdown") -> str:
        """Every pick the user approved AND rejected, and how each did vs the index (TA-125 / S&P 500)
        since the decision day. Shows whether the app's picks and the user's gut add value, plus a live
        record per strategy card. Price return; small samples are mostly luck. Not financial advice."""
        sb = state.run(lambda md: scoreboard(md))
        return sb.model_dump_json() if response_format == "json" else sb.to_markdown()

    @mcp.tool(name="oivey_alerts", title="Recent watcher alerts", annotations=READ_LOCAL)
    def alerts_tool(
        limit: Annotated[int, Field(ge=1, le=100, description="How many, newest first")] = 20,
    ) -> str:
        """Alerts the background watcher raised (moves, stop-losses, score drops, red flags, earnings,
        news, cap) and whether they reached Telegram, plus whether markets are open now."""
        def go(md: MarketData) -> str:
            rows = md.store.recent_alerts(limit)
            lines = [f"Markets now: {market_hours.status_line(dt.datetime.now(dt.timezone.utc))}", ""]
            if not rows:
                lines.append("No alerts yet. The watcher runs from Windows Task Scheduler (see README, step 4).")
            for r in rows:
                status = r["sent_via"] or ("failed: " + r["last_error"] if r["last_error"] else "queued")
                lines.append(f"- {r['created_at'][:16]} UTC [{r['trigger']}] {r['message']}  \n  _delivery: {status}_")
            return "\n".join(lines)
        return state.run(go)

    return mcp


def _pct(v: float | None) -> str:
    return "n/a" if v is None else f"{v * 100:+.1f}%"


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")  # stderr
    create_server().run()


if __name__ == "__main__":
    main()
