# Oi Vey My Shekels — project brief

A personal investing **research + discipline** app for one user (O.H., based in Israel).
It finds and double-checks stocks with proven strategies, watches the portfolio, and
keeps the user honest. **It never trades.** The user approves every pick and places
every order himself in his broker.

Owner profile: self-taught Python dev (Python, Anthropic API, PowerShell, automation),
Windows PC. Talk to him casually and bluntly, no jargon without explaining it. When
explaining something, give a simple version and a detailed version.

---

## Hard rules (never break these)

1. **No trade execution. Ever.** No broker order API, no `place_order` tool, no MCP
   tool that moves money. The flow ends at an approval card; the user buys/sells in his
   broker, then logs it in the app ("bought X shares at Y").
2. **Approval gate.** Nothing enters the portfolio without an explicit user action.
3. **Every number shows its source and timestamp.** Free data is delayed and sometimes
   wrong; the UI and tool outputs must say where each figure came from and when.
4. **Overlap is not cause.** Events matched to price moves are labeled "happened at the
   same time", never "caused".
5. **Not financial advice.** The app is a research/discipline tool. Say so in the UI
   footer and in MCP tool descriptions.
6. **Secrets** (Finnhub key, Telegram bot token) live in `.env`, never in git.
   `.env` is in `.gitignore` from the first commit.
7. **Always benchmark.** Every stock, strategy and the app's own picks are compared
   against just holding the index (TA-125 for Israeli stocks, S&P 500 for US).

---

## The workflow (what the app does)

### Step 1 — Strategy library
Turn 10–15 proven investing strategies into **strategy cards** the code can score.
Selection test: the author has a public, verifiable track record OR there is
backtest/academic evidence the strategy beat the market over decades. NOT "people
say they got rich after reading the book" (survivorship bias). No book text is
stored or reproduced — only the rules, in our own words.

Each card = `{id, name, source_book, core_idea, rules[] (machine-checkable filters
with thresholds), evidence (track record / studies + links), when_it_fails,
score_fn}`.

Starter candidates (research and confirm before coding): Graham defensive investor,
Lynch PEG, Greenblatt Magic Formula, Piotroski F-score, O'Neil CAN SLIM, dividend
growth (Dividend Aristocrats style), Fisher/Buffett quality (only the quantifiable
parts: ROE, margins, low debt), momentum (12-1 month). Bogle index = the benchmark
every card is measured against.

Mindset books (Psychology of Money, Random Walk, Four Pillars…) become **risk
rules**, not stock filters.

Strategies decay after they become famous → track each card's live performance from
the day it's added, not just its history.

### Step 2 — Picks, double-check, approval, watcher
- **Layer 1 — strategy match:** which cards a stock passes + score per card + overall
  0–100 score.
- **Layer 2 — red-flag scan (independent of strategy):** rising debt, falling
  earnings, share dilution, negative news. A pick reaches the user only if it passes
  both layers.
- **Approval card:** stock, why, score, passes/fails, red flags, crisis report card,
  suggested position size, buttons **Approve / Reject / Wait 24h**. Every decision
  logs the user's reason (decision journal).
- **Watcher** (separate background process, NOT the MCP server — MCP servers only run
  when Claude calls them): checks held + watchlist stocks every 5 min **during market
  hours only**. Silent unless a trigger fires:
  - stock moves more than X% today (user-set)
  - stop-loss level hit
  - strategy score drops by more than N points
  - position weight near/over the per-stock cap
  - earnings date tomorrow / major news
  Alerts go to Telegram (bot) and/or a Windows desktop notification. Plus a daily
  summary after market close.
  Note: free data is ~15–20 min delayed. Alerts only, not day trading.
- **Scoreboard:** every pick the user approved AND rejected, and how each did vs the
  index since. Shows whether the app (and the user's gut) actually adds value.

### Step 3 — Events & crisis report card
- **Unusual move detection:** abnormal return = stock return − index return. Flag
  days/weeks where the abnormal move is ≥ 3× the stock's normal daily swing (stdev).
- **Event sources, ranked by explanatory priority:**
  1. company events (earnings dates, splits, dividends) — from Yahoo
  2. market-wide moves (index moved too)
  3. world events — curated timeline file (`data/events.yaml`: 2008 crisis, COVID
     crash Mar 2020, 2022 rate hikes, Oct 7 2023 for TASE, wars, elections…) plus
     GDELT for historical news.
- Events are pinned on the price chart as markers, labeled "overlapped".
- **Crisis report card per stock:** for each major event — drop vs index, time to
  recover to the previous high, came back stronger or stayed broken. Feeds into the
  overall score.

### Step 4 — Money Health gate & guardrails
- **Gate (first screen, before any picks):** emergency fund (months of expenses)?
  high-interest debt? time horizon (money needed within ~5 years stays out of single
  stocks)? risk-tolerance quiz. If the gate fails, the app says what to fix first
  instead of showing picks.
- **Guardrails:** max % per single stock (user-set, default 8%); core/satellite split
  (most money in index funds, app picks = satellite); show real cost of each trade
  (broker fees, USD/ILS conversion, capital-gains tax).
- **Behavior guard:** cooling-off timer — approving a buy right after a big spike or a
  sell right after a big drop forces a 24h wait and shows the crisis report card first.
- Israeli specifics (keren hishtalmut, kupat gemel lehashkaa, capital-gains tax rules)
  change over time → research them fresh from official sources with links when
  building this step; don't hardcode from memory.
- Knowledge sources, in priority: regulators/official (Israel Securities Authority,
  Bank of Israel, SEC Investor.gov), research with data (SPIVA, Vanguard, academic),
  proven books (rules only). No influencers.

---

## Data stack

All providers sit behind ONE swappable data layer (`data/providers/`), because free
APIs change limits and break without warning.

| Need | Source | Notes |
|---|---|---|
| Prices, history, basic fundamentals (US + TASE) | Yahoo Finance via `yfinance` | Free, no key, unofficial — can break. TASE tickers end `.TA`. **TASE prices come in agorot (ILA): divide by 100 → ILS.** |
| Live US quotes + company news (watcher) | Finnhub free key | ~60 calls/min, personal non-commercial use. Candles/history and non-US are premium → keep history on Yahoo. |
| TASE official (later, if Yahoo TASE data is spotty) | TASE Data Hub / public TASE API | Public endpoint is geofenced to Israeli IPs — fine from the user's PC. |
| US fundamentals (source of truth) | SEC EDGAR | Free, official filings. |
| Israeli company filings | Maya (TASE) | |
| Macro | FRED (US), Bank of Israel (rate, USD/ILS) | |
| Historical news/events | GDELT + `data/events.yaml` | |
| **Not used** | Alpha Vantage | Free tier is 25 requests/day — useless here. |

Verify current free-tier limits on each provider's pricing page before relying on them.

### Storage — SQLite (one file, `data/oivey.db`)
Tables (starting point, refine as needed):
- `prices` (ticker, date, open, high, low, close, adj_close, volume, source, fetched_at) — cache to stay under rate limits
- `fundamentals` (ticker, field, value, as_of, source)
- `strategies` (id, name, rules_json, evidence, added_at)
- `scores` (ticker, strategy_id, score, details_json, computed_at)
- `picks` (id, ticker, score, red_flags_json, created_at, status: pending/approved/rejected/waiting, user_reason, decided_at)
- `positions` (ticker, shares, cost_per_share, currency, opened_at, closed_at)
- `alerts` (id, ticker, trigger, message, created_at, sent_via)
- `events` (date, title, category, scope: world/market/company, ticker NULL, source)
- `settings` (key, value) — caps, stop-losses, trigger thresholds, money-health answers

Add DuckDB later only if backtests get slow.

---

## Architecture

```
oi-vey-my-shekels/
  CLAUDE.md
  .env.example            # FINNHUB_API_KEY=, TELEGRAM_BOT_TOKEN=, TELEGRAM_CHAT_ID=
  pyproject.toml
  src/oivey/
    data/providers/       # yahoo.py, finnhub.py, base.py (common interface)
    data/store.py         # SQLite access
    strategies/           # one module per strategy card + registry
    analysis/             # indicators, abnormal returns, red flags, crisis card, benchmark
    money_health/         # gate, guardrails, behavior guard
    mcp_server.py         # FastMCP, stdio — Claude Desktop integration
    watcher.py            # background loop / scheduled job + alerting
    dashboard/            # local web UI (style A, see below)
  data/events.yaml
  tests/                  # pytest; analysis tested on fixed fixture data, offline
```

- **Language:** Python 3.11+. Pydantic for validation. `pytest`.
- **MCP server:** official MCP Python SDK (FastMCP), **stdio transport**, server name
  `oivey_mcp`, tools prefixed `oivey_`. All tools read-only except journaling/logging
  ones (log a decision, log a manual trade, edit watchlist/settings). Tools: quote,
  analyze stock (all cards + red flags + crisis card), compare vs benchmark, list
  pending picks, explain a price move (with events, labeled overlap), portfolio view,
  log decision, log trade, watchlist, money-health status. Proper annotations
  (`readOnlyHint` etc.), Pydantic inputs, markdown/json output option, actionable
  error messages.
- **Watcher:** Windows Task Scheduler job (or always-on process) — set it up with a
  PowerShell script in the repo.
- **Dashboard:** local web app (FastAPI + a light frontend, or similar), runs on
  localhost.

---

## UI — style A "Terminal" (chosen)

Mockup: https://claude.ai/artifact/V4TMEDYL2Wib2q8AHDFGMh (artboard "A · Terminal").

- Dark, dense, pro-terminal feel. Header wordmark: **OI VEY MY SHEKELS_**
- Colors: background `#0B0F14`, panels `#121821`, borders `#222B36`, text `#E6EDF3`,
  muted `#8B98A5`, accent green `#3DDC97`, warning amber `#F5B841`, loss red
  `#FF6B6B`, secondary line blue `#5B9BFF`.
- Fonts: IBM Plex Mono (numbers, labels, headers), IBM Plex Sans (body).
- Layout: top nav (DASH / PICKS / WATCHER / STRATEGIES / SCOREBOARD) + market status +
  last/next watcher check · Money Health chip row · portfolio-vs-benchmark chart with
  event markers (left, wide) + approval card with score ring, Layer 1/Layer 2 lists,
  crisis card, APPROVE / REJECT / WAIT 24H (right) · holdings table + watcher alerts
  feed with scoreboard line.
- "SAMPLE DATA" badge whenever data isn't live. No buy button anywhere.

---

## Build order (each step must work on its own before the next)

1. **Data layer + SQLite.** Provider interface, Yahoo + Finnhub providers, caching,
   ILA→ILS fix. Done when: fetching AAPL and a `.TA` stock works live and the second
   call comes from cache.
2. **Strategy library.** Research the cards (with sources), implement scoring,
   benchmark comparison. Done when: every card scores a test stock and the score
   breakdown is explainable.
3. **MCP server.** Done when: it connects in Claude Desktop and Claude can analyze and
   double-check a stock in chat. Add `claude_desktop_config.json` instructions to the
   README.
4. **Watcher + alerts.** Done when: a forced trigger sends a Telegram message, and
   it's silent outside market hours.
5. **Events + crisis report card.** Done when: a stock's chart data includes abnormal
   moves with overlapping events, and the crisis card has numbers.
6. **Money Health gate, guardrails, behavior guard, scoreboard.**
7. **Dashboard in style A.**

Write tests for analysis code against fixed fixture data so they run offline.
Commit after each working step.
