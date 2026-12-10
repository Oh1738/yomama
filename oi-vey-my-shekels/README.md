# Oi Vey My Shekels_

Personal investing **research + discipline** tool. **It never trades** — you approve every
pick and place every order yourself in your broker. **Not financial advice.**

See `CLAUDE.md` for the full brief and build order.

## Setup (Windows, PowerShell)

```powershell
cd oi-vey-my-shekels
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
copy .env.example .env   # then put your Finnhub key in .env (optional for step 1)
```

## Step 1 check — data layer + cache

```powershell
oivey-fetch AAPL TEVA.TA
```

Fetches ~30 days twice per ticker; the 2nd call must say `from_cache=True`. TASE prices are
shown in **ILS** (Yahoo sends agorot; we divide by 100). Every number shows its source and
fetch time. Data lives in `data/oivey.db` (git-ignored).

## Step 2 — strategy library

```powershell
oivey-analyze AAPL TEVA.TA      # score against all 10 cards + compare vs S&P 500 / TA-125
oivey-analyze --cards           # list the cards, their evidence links and when they fail
oivey-analyze AAPL --json       # machine-readable
```

10 cards (`src/oivey/strategies/cards.py`): Graham defensive, Lynch PEG, Greenblatt Magic Formula,
Piotroski F-score, O'Neil CAN SLIM, Dividend growth, Quality (Buffett/Fisher), Momentum 12-1,
Low volatility, Shareholder yield. Each has rules in plain words, evidence links, an evidence
strength (strong = peer-reviewed, moderate = author's record / practitioner backtest), when it
fails, and how we adapted it.

How scoring works:
- **Rule**: full credit if met; partial credit on a straight line between the "soft" value and the
  threshold; zero beyond. Losses / negative equity count as a **fail**, never as "no data".
- **Card score** = weighted average of rule credits (0–100). **Pass** = score ≥ pass mark AND every
  **[core]** rule fully met. Under 70% data → "insufficient data". Banks/utilities skip cards that
  don't fit them; non-payers skip the dividend card.
- **Overall** = average of scored cards, strong evidence weighted 1.0, moderate 0.6.
- Every score is saved in the `scores` table; each card's `added_at` is fixed on first run so its
  live performance can be tracked (published strategies decay — McLean & Pontiff 2016).

Data honesty notes:
- Valuation ratios are computed by us, not taken from Yahoo: Yahoo divides ILS prices by USD
  earnings for TEVA.TA-style stocks (P/E 95 instead of ~30). We convert with Yahoo's FX rate.
- Multi-class companies (GOOGL, BRK-B) use all share classes.
- Free Yahoo statements cover ~4 years, so "10-year" rules are checked over what's available.
- Benchmark comparison is price return on both sides (no TA-125 total-return series on Yahoo).

## Step 3 — use it from Claude Desktop (MCP server)

The server is `oivey_mcp` (stdio). Claude Desktop starts it for you.

1. Find the full path of your venv's Python (in the project folder, venv activated):
   ```powershell
   python -c "import sys; print(sys.executable)"
   ```
   e.g. `C:\Users\you\oi-vey-my-shekels\.venv\Scripts\python.exe`
2. Claude Desktop → **Settings → Developer → Edit Config**. That opens `claude_desktop_config.json`
   (usually `%APPDATA%\Claude\claude_desktop_config.json`). Add:
   ```json
   {
     "mcpServers": {
       "oivey": {
         "command": "C:\\Users\\you\\oi-vey-my-shekels\\.venv\\Scripts\\python.exe",
         "args": ["-m", "oivey.mcp_server"]
       }
     }
   }
   ```
   (Double backslashes inside JSON. Keep any `mcpServers` entries you already have.)
3. Fully quit Claude Desktop (tray icon → Quit) and reopen. The tools appear under the
   tools/connectors icon. `.env` and `data/oivey.db` are found automatically from the project
   folder; set `"env": {"OIVEY_DB_PATH": "..."}` in the config only if you want the DB elsewhere.
4. Try: *"Analyze TEVA.TA and double-check it"*, *"Propose KO as a pick"*,
   *"I bought 10 TEVA.TA at 126.6 with 5 shekel fees"*, *"Show my portfolio"*.

Tools (all names start with `oivey_`):

| tool | what it does | writes? |
|---|---|---|
| `oivey_get_quote` | delayed price + source/time | no |
| `oivey_analyze_stock` | 10 cards + red flags + crisis report card + vs index; says if it may be a pick | saves score history only |
| `oivey_explain_move` | a day's move vs the index + what happened at the same time (earnings, market, world events, news) | no |
| `oivey_compare_vs_benchmark` | 1m–5y vs TA-125 / S&P 500 | no |
| `oivey_list_strategies` | cards, rules, evidence links, when they fail | no |
| `oivey_list_picks` | approval cards (open/approved/rejected/...) | no |
| `oivey_portfolio` | holdings from your logged trades, ILS value, weight vs cap, vs index | no |
| `oivey_create_pick` | adds a PENDING pick only if both layers pass | journal |
| `oivey_log_decision` | your approve / reject / wait-24h + reason | journal |
| `oivey_log_trade` | a trade YOU already placed in your broker (rejects agorot typos) | journal |
| `oivey_watchlist` | list / add / remove | journal |
| `oivey_settings` | alert thresholds, per-stock cap, stop-loss prices | settings |
| `oivey_alerts` | what the watcher sent and whether it reached Telegram | no |
| `oivey_money_health` | the gate: emergency fund, debt, 5-year money, risk quiz; sources | your answers (local) |
| `oivey_check_trade` | BEFORE you trade: real cost (fee, FX, tax estimate), cap + core/satellite, cooling-off | starts a 24h timer |
| `oivey_scoreboard` | approved AND rejected picks vs the index since you decided | no |

There is **no** tool that places an order. "Approve" only writes to your journal.
Coming later: explain a price move (step 5), money-health status (step 6).

Logs go to Claude Desktop's MCP log (`%APPDATA%\Claude\logs\mcp-server-oivey.log`) if something
goes wrong. Debug outside Claude with the MCP Inspector: `npx @modelcontextprotocol/inspector`
then command = your venv python, args = `-m oivey.mcp_server`.

## Step 4 — the watcher (Telegram alerts, market hours only)

**Simple version:** a small job runs every 5 minutes in the background. If TASE or the US market
is open, it checks your holdings and watchlist and messages you on Telegram only when something
happens. When the markets are closed it does nothing. After the last market closes you get one
short daily summary. It never buys or sells.

### 1. Make a Telegram bot (2 minutes, once)
1. In Telegram, open **@BotFather** → send `/newbot` → pick a name → it gives you a token like
   `123456:ABC...`. Put it in `.env` as `TELEGRAM_BOT_TOKEN=...`.
2. Open your new bot and press **Start** (or send "hi").
3. Get your chat id and put it in `.env` as `TELEGRAM_CHAT_ID=...`:
   ```powershell
   .venv\Scripts\oivey-watch --find-chat-id
   ```
4. Test it - you should get a message within seconds:
   ```powershell
   .venv\Scripts\oivey-watch --test-alert
   ```
Optional: `OIVEY_DESKTOP_NOTIFY=1` in `.env` also pops up a Windows notification (uses Windows
PowerShell's built-in notification API).

### 2. Install it in Task Scheduler
```powershell
powershell -ExecutionPolicy Bypass -File scripts\install-watcher.ps1
```
It runs `pythonw -m oivey.watcher` every 5 minutes while you're logged in (no console window).
Remove it with `scripts\uninstall-watcher.ps1`. Log: `data\watcher.log`. Rather keep a window
open? `oivey-watch --loop` does the same thing in the foreground.

### What it alerts on
| trigger | when | setting (default) |
|---|---|---|
| big move | a stock moved more than X% today; again at 2X, 3X… (shows the index's move too) | `move_alert_pct` (5) |
| stop-loss | a holding is X% below your average cost, or at your own stop price | `stop_loss_pct` (15), `stop_loss:TEVA.TA` |
| score drop | overall strategy score fell N points since the last check (daily) | `score_drop_points` (10) |
| red flag | a new high-severity red flag (daily) | - |
| earnings | report today or next trading day (Yahoo calendar, daily) | - |
| news | new headline with lawsuit/probe/downgrade-type words (hourly, keyword match only) | - |
| cap | a holding is near (90%) or over your per-stock cap | `max_position_pct` (8) |

Each alert is sent once per situation (no spam every 5 minutes) and says where its numbers
come from and when. If Telegram is down, alerts are retried for 6 hours, then dropped. Old news
is never sent late.

Change settings from Claude (*"set my move alert to 4%"*, *"stop-loss on TEVA.TA at 110"*) or:
```powershell
.venv\Scripts\oivey-watch --set move_alert_pct=4 --set stop_loss:TEVA.TA=110
.venv\Scripts\oivey-watch --status      # markets now, what's watched, settings, recent alerts
.venv\Scripts\oivey-watch --force --dry-run   # check now even if closed; show, don't send
```

**Detailed version - market hours:**
- **TASE** (Monday-Friday since 5 Jan 2026): Mon-Thu 09:59-17:25, Fri 09:59-13:50, Israel time.
- **US**: 09:30-16:00 New York time, with NYSE holidays and 13:00 early closes computed from NYSE's rules.
- The watcher keeps checking for 20 minutes after the close, because free data is ~15-20 min late.
- TASE holidays follow the Hebrew calendar and public lists disagree, so they're not hardcoded.
  Instead the watcher only checks a market once its index (TA-125 / S&P 500) has a bar for
  today. On a holiday it stays quiet, and it's also quiet for the first few minutes of each session.
- Only TASE (`.TA`) and US stocks are watched.

## Step 5 — events + crisis report card

**Simple version:** the app now spots days when a stock moved way more than the market,
and lists what *happened at the same time* (earnings, the whole market falling, a war, an
election...). It also grades how each stock behaved in every big crash since 2007.

Ask Claude things like:
- "Why did TEVA.TA jump on 2026-07-29?" → `oivey_explain_move`
- "What were LUMI.TA's weirdest moves this year?" → `oivey_explain_move` with no date
- "How did ESLT.TA do in crises?" → the crisis card is part of `oivey_analyze_stock`

**Detailed version:**
- **Abnormal move** = stock return − index return (TA-125 for `.TA`, S&P 500 otherwise).
  A day is *unusual* when it's ≥ 3× the stock's normal daily swing (its standard deviation
  over the previous ~250 trading days). A week is checked too (swing × √days), so a slow
  slide with no single big day still shows up.
- **What overlapped**, in this order:
  1. company events from Yahoo: earnings (EPS vs estimate, surprise %), splits, dividends.
     Yahoo's earnings history for some TASE lines is stale (TEVA.TA stops in 2013), so for a
     `.TA` stock with no recent earnings the app uses the same company's US listing, but only
     if the names match.
  2. the whole market moving (index ≥ 2× its own normal swing)
  3. world events from `data/events.yaml`: within 3 days, or a crisis window the move falls in
  4. news headlines from [GDELT](https://www.gdeltproject.org/) (free, worldwide, any language).
     Only the last ~12 months, max 1 request per 5 s, so a request can take ~15 s.
     If GDELT is busy the rest still works.
- Everything is labeled **"happened at the same time"**. It's an overlap, not proof of cause.
- **Crisis report card**: for each crisis window in `data/events.yaml` that applies to
  the stock's market (2008, 2011, 2015-16, Q4 2018, COVID, 2022 hikes, plus Oct 7 2023 and
  the June 2025 Israel-Iran war for TASE, and the April 2025 tariff shock):
  - drop from the pre-crisis high (highest close in the 2 weeks before) to the low, vs the index's drop
  - time to get back to that high
  - verdict: *held up* (fell < 5%), *came back stronger* (recovered and beat the index from the
    crisis start to 1 year after its low), *recovered, lagged the index*, *not recovered yet*,
    *stayed broken* (not back 2 years after the low)
  - score per crisis 0-100 = up to 50 for falling less than the index + up to 50 for the outcome
- **Overall score** = 85% strategy cards + 15% crisis card (only when ≥ 2 crises could be
  measured). The watcher only compares scores made the same way, so this change can't
  fire a fake "score dropped" alert.
- First analysis of a stock downloads prices back to 2007 (cached after that).
- **Edit `data/events.yaml` freely.** Every event needs a `source` link. Add a `crisis:` block
  to make it a crisis-card row. Point `OIVEY_EVENTS_FILE` at another file if you keep your own.
- For the dashboard (step 7): `oivey.analysis.explain.chart_data(md, "TEVA.TA")` returns
  prices, the index rebased to the stock, abnormal moves with their overlaps, event markers
  and crisis bands.

## Step 6 — Money Health gate, guardrails, behavior guard, scoreboard

**Simple version:** before the app shows you any pick, it checks your basics. Do you have an
emergency fund? Any expensive debt? Is any of this money needed in the next 5 years? Plus a
quick risk quiz. Fail one and it tells you what to fix first. Before you trade, it shows the
*real* cost (fees, dollar conversion, tax) and whether you'd break your own limits. Buying
right after a spike, or selling right after a crash, triggers a 24-hour "sleep on it". The
scoreboard shows whether your approvals (and rejections) actually beat the index.

Tell Claude: *"Let's do my money health check"*, then *"I'm thinking of buying 10 TEVA.TA at
120, check it"*, then *"Show my scoreboard"*.

**Detailed version:**
- **Gate** (`oivey_money_health`). Picks are blocked until it passes; your answers stay in your local DB.
  - EMERGENCY FUND: ≥ 3 months of expenses ([Investor.gov](https://www.investor.gov/sites/investorgov/files/2019-02/Saving-and-Investing.pdf)).
  - DEBT: no credit-card / minus / non-bank debt (~8%+) ([Investor.gov](https://www.investor.gov/introduction-investing/investing-basics/save-and-invest/pay-credit-cards-or-other-high-interest)).
  - 5-YEAR MONEY: nothing you'll need within ~5 years in single stocks ([Investor.gov](https://www.investor.gov/introduction-investing/getting-started/asset-allocation)).
  - RISK: 5-question quiz. Low tolerance doesn't block, but it holds single stocks to 5%
    ([ISA first steps](https://www.investors.isa.gov.il/nav-index/nav-bar/getting-started?nav_node=menu-612dd843cbed9)).
- **Guardrails** (`oivey_check_trade`):
  - Per-stock cap (`max_position_pct`, default 8%).
  - Core/satellite: single stocks ≤ `satellite_max_pct` (default 20%) of your investments. Index funds count as core.
    Mark logged ones with `core_tickers`, and enter money held elsewhere (gemel lehashkaa, hishtalmut...) as `core_elsewhere`.
    Why: 79% of active US large-cap funds trailed the S&P 500 in 2025 ([SPIVA](https://www.spglobal.com/spdji/en/spiva/article/spiva-us-year-end-2025/)).
  - Real cost:
    - your broker fee (`fee_pct_tase`, `fee_min_tase`, `fee_pct_us`, `fee_min_us`)
    - ILS↔USD conversion (`fx_spread_pct`, at Yahoo's live rate)
    - for sells, a capital-gains tax estimate
  - **The fee defaults are placeholders.** Set your broker's real numbers.
- **Israeli tax facts used** (researched 2026-12-10; rules change, so open the links):
  - 25% on the real capital gain, 30% for a 10%+ shareholder
    ([Tax Authority form 1322](https://www.gov.il/BlobFolder/service/reporting-and-payment-2025-annual-tax-report-for-individuals/he/Service_Pages_Income_tax_annual-report-2026_1322-2025.pdf)).
    The app estimates on the nominal ILS gain, so it errs high.
  - Surtax: +3% above 721,560 ILS/yr (2026)
    ([2026 booklet](https://www.gov.il/BlobFolder/generalpage/income-tax-monthly-deductions-booklet/he/generalInformation_income-tax-monthly-deductions-booklet_monthly-deductions-booklet-2026.pdf)),
    plus +2% on capital income since 2025 ([instruction 05/2025](https://www.gov.il/BlobFolder/policy/inst-05-2025/he/IncomeTax_inst-05-2025.pdf)).
  - US dividends: 25% withheld with a W-8BEN, 30% without ([IRS treaty table](https://www.irs.gov/pub/irs-lbi/tax-treaty-table-1.pdf)).
  - Keren hishtalmut: gains tax-free after 6 years ([Kol Zchut](https://www.kolzchut.org.il/he/%D7%A7%D7%A8%D7%9F_%D7%94%D7%A9%D7%AA%D7%9C%D7%9E%D7%95%D7%AA)).
  - Kupat gemel lehashkaa: up to 83,641 ILS/yr. Withdraw any time paying 25% on the real gain, or
    tax-free as a monthly annuity from 60 ([Kol Zchut](https://www.kolzchut.org.il/he/%D7%A4%D7%98%D7%95%D7%A8_%D7%9E%D7%9E%D7%A1_%D7%A2%D7%9C_%D7%A8%D7%95%D7%95%D7%97%D7%99%D7%9D_%D7%91%D7%A7%D7%95%D7%A4%D7%AA_%D7%92%D7%9E%D7%9C_%D7%9C%D7%94%D7%A9%D7%A7%D7%A2%D7%94_%D7%94%D7%9E%D7%A9%D7%95%D7%9C%D7%9E%D7%AA_%D7%9B%D7%A7%D7%A6%D7%91%D7%94_%D7%9C%D7%90%D7%97%D7%A8_%D7%92%D7%99%D7%9C_60)).
    Fill these tax-advantaged buckets before a taxable account.
  - All facts and links live in `src/oivey/money_health/knowledge.py`. `oivey_money_health` with action `sources` lists them.
- **Behavior guard**: a buy after a rise of ≥ `spike_pct` (default 10%) in 5 sessions, or an
  unusual up-day in the last 3, triggers it. So does the mirror case for sells.
  - Approving such a pick turns into a forced 24h wait, and the crisis report card is shown first.
  - `oivey_check_trade` starts the same 24h timer.
  - Logging a trade made during a cooling-off is still allowed (the journal records reality), with a note.
- **Scoreboard** (`oivey_scoreboard`): every approved and rejected pick, measured from the close on the
  decision day vs the index. Shows:
  - the average excess return for approved and for rejected picks
  - "your gut" = approved minus rejected
  - each strategy card's live record

  Under 10 decisions it says it's too early to tell skill from luck.

## Step 7 — the dashboard (style A "Terminal")

**Simple version:** one dark screen in your browser with everything on it: your money health,
how your portfolio did vs just buying the index, the pick waiting for your OK, your holdings,
and the watcher's alerts. It runs on your PC only. There is no buy button. APPROVE writes your
reason in the journal, and you place the order in your broker yourself.

```powershell
oivey-dash            # opens http://localhost:8765 with your real data (data\oivey.db)
oivey-dash --sample   # made-up DEMO companies in a throwaway DB, badge "SAMPLE DATA"
```

Try `--sample` first to look around. Stop it with Ctrl+C. `--port 9000` picks another port,
and `--no-browser` skips opening the browser.

**Detailed version:**
- **DASH**:
  - Money Health chips. The approval card is replaced by "fix these first" while the gate fails.
  - The portfolio chart is a time-weighted daily return in shekels, so adding money isn't "performance". The lines:
    - **you**
    - **your index mix**: each holding's money in its own index (TA-125 / S&P 500, in ILS). The headline "vs your index mix" is you minus this line, so currency moves don't count as stock-picking skill.
    - **TA-125**
    - **S&P 500 in ILS**
  - Event markers E1, E2... are world events from `data/events.yaml` plus your holdings' unusual moves. Each is labeled "overlapped": same time, not proof of cause.
  - Click any ticker for its own chart vs the index, with:
    - crisis windows shaded
    - unusual-move dots
    - what happened at the same time
  - The approval card shows:
    - the score ring
    - Layer 1 cards and Layer 2 red flags
    - the crisis report card
    - the suggested size (the 8% cap, kept inside your satellite limit)
    - APPROVE / REJECT / WAIT 24H, each needing a reason
  - The behavior guard works here too: approving right after a spike becomes a forced 24h wait, with the crisis card shown.
  - Holdings show weight, P/L, vs index since your first buy, and the latest score. Index funds you marked core (`core_tickers`) are exempt from the per-stock cap.
  - The watcher feed ends with the scoreboard line.
- **PICKS**: all open picks plus your decision journal (decided picks, with your reasons).
- **WATCHER**: all alerts, market status, last/next watcher check, the watchlist and every threshold.
- **STRATEGIES**: the cards with their evidence links and their live record. **SCOREBOARD**: the full table.
- **Sources everywhere**:
  - The first source line is shown under each panel; "SOURCES & NOTES" unfolds the rest.
  - Hover a ticker for its price source and fetch time.
  - "DELAYED DATA" means free data that is about 15-20 min late.
  - If a source fails, an amber box says which panel is missing, instead of showing old numbers as if they were fine.
- **Safety**:
  - It listens on 127.0.0.1 only and has no login, so it can't be opened from other machines.
  - Other host names are refused, which stops "DNS rebinding" tricks.
  - The only write (your decision) needs a custom header plus same-origin JSON, so another website open in your browser can't click APPROVE for you.
  - All text is inserted as text, never as HTML.
- The watcher now records its last run, which the header shows as LAST CHECK / NEXT. If a market is open and no check ran in 15 minutes, it says "watcher not running?".

## Tests (offline)

```powershell
pytest
```

## Data notes
- Yahoo (yfinance): free, unofficial, ~15–20 min delayed, can break → `pip install -U yfinance`.
- Finnhub free key: US quotes + news only; history is premium so it stays on Yahoo.
- News for the red-flag check: US stocks use Finnhub when you have a key, and everything
  else (all `.TA` stocks, or US without a key) uses Yahoo's news. If one source fails the
  next is tried. Yahoo tags stories loosely, so a story is kept only if the company's name
  or symbol is in its title/summary. Stories are in English (Globes, Benzinga, Simply Wall
  St...), Hebrew-only outlets and Maya filings aren't covered yet.
- Cached history auto-refreshes if Yahoo re-adjusts past prices (splits/dividends).
- All stored fundamentals ratios are fractions (0.05 = 5%), including dividend yield and debt/equity.
