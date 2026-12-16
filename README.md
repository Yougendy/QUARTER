# QUARTER — 15-Minute Crypto Signal Research Dashboard

## About the project

QUARTER was a week-long personal passion project by Yougendy Mauricette, developed in collaboration with OpenAI Codex. I used AI-assisted development to explore real-time market data, technical indicators, predictive research, and interactive dashboard design. This project is an experimental research tool, not a live trading system or a claim of proven profitability.

## v1.7 — Automatically follow contracts, estimate target-side outcomes using time left

**This version directly addresses two requests:** (1) the 15-minute YES/NO scenario must consider the target, time remaining, and expected move rather than blindly mirroring trend; (2) contract IDs and reference estimates should roll automatically, without manually entering each new 15-minute window.

**Installation over v1.6 (macOS):** Stop Uvicorn (`Control+C`). Download `QUARTER_v1_7_auto_target_patch.zip` to Downloads, then:

```bash
cd ~/Downloads/kalshi_crypto_signal_dashboard
mkdir -p data
cp data/dashboard.sqlite3 data/dashboard.sqlite3.pre-v17.backup 2>/dev/null || true
unzip -o ~/Downloads/QUARTER_v1_7_auto_target_patch.zip
source .venv/bin/activate
set -a; source .env; set +a
python -m uvicorn dashboard.main:app --host 127.0.0.1 --port 8765
```

Open `http://127.0.0.1:8765` and hard-refresh with **Command+Shift+R**. The patch contains source and documentation ONLY—no `.env`, `.venv`, SQLite database, or `data/` folder. Model training history and existing manual position tracking survive. If your DB is set to another `DATABASE_PATH`, back that file up instead.

### What actually changed

- **Automatic ticker rollover:** Uses Kalshi's public `GET /markets?series_ticker=...&status=open` endpoint on the known 15-minute BTC/ETH/SOL/XRP series. Each ticker is taken from the API response, not generated or guessed. The tracker refreshes every ~12s (even if your old `.env` contains the v1.6 default 45s). It picks the nearest **currently active** 15-minute cutoff. The previous market's target and quotes are never carried to its successor. Unknown rules and API outages show a diagnostic, not a fabricated market.
- **Automatic reference estimate:** For the Kalshi 15-minute *paired-averages* product, the public market metadata does **not** include the official reference (the first CF Benchmarks 60-second index average). QUARTER displays a **Coinbase opening-minute proxy** made from 1-second observed timestamps if enough were collected before the window opened, or a *coarse* OHLC4 estimate of the previous completed Coinbase 1-minute candle. These two methods have visibly different labels. No future prices or previous-window targets are substituted. **This number is not Kalshi's exact limit.**
- **Time-aware target scenario:** A separate **15M Target Radar** compares live price vs the reference estimate, the time remaining, realized 1-minute volatility scaled to remaining time, and an intentionally bounded short-term momentum drift. During the final minute, it incorporates the observed part of Coinbase's final-minute price average when sampling is sufficiently dense. It outputs a **YES/UP or NO/DOWN research scenario** or **WAIT** when too close, stale or missing inputs. It explains the reference gap, available time, expected movement scale and whether technical momentum agrees. It **does not** output a calibrated win percentage.
- **Unchanged v1.4 trend/scalp engine:** Existing `scalp.py` rules, `ENTRY CANDIDATE` checks, technical indicators, learning logic and data format remain unchanged. New target scenario is a separate panel. Price streaming at ~250ms and analysis at ~750ms remain.
- **UI:** 4 continuously refreshing target tiles, automatic-contract status, Coinbase proxy tags in asset cards and chart overlays, plus target-aware details in the selected asset anatomy panel. The stricter **Official Kalshi call may still say WAIT**; see the explanation below.

### Precision limitation (critical)

**Kalshi's 15-minute crypto contracts compare the last 60 seconds of the CF Benchmarks index *before closing* with the last 60 seconds *before opening*.** Coinbase alone cannot exactly reconstruct either official average. Kalshi's [CF Benchmarks API passthrough](https://docs.kalshi.com/cfbenchmarks/rest-passthrough) requires authenticated API access and appropriate entitlements, and the [real-time CF reference index WebSocket](https://docs.kalshi.com/websockets/cfbenchmarks-value) is authenticated as well. This version intentionally does not request Kalshi trading credentials or place trades. It **automatically updates the contract and the displayed proxy reference**, but **cannot claim it has automatically updated Kalshi's authoritative strike**.

The display distinguishes:

| Field | Meaning |
|---|---|
| **15M TECHNICAL LEAN** | Original v1.4-style directional analysis, independent of contract target |
| **15M Target Radar** | Time- and reference-aware Coinbase-proxy YES/NO scenario; *not* official settlement |
| **Official Kalshi outcome** | Conservative, mostly WAIT for these CF paired-average markets until authoritative benchmark data and a verified outcome estimator exist |
| **Scalp Radar** | Unchanged 5s/15s early-shift scanner, not an instruction to buy |

Using more seconds of price history and a shorter forecast horizon does not guarantee higher accuracy. The new target scenario is **an uncalibrated heuristic** and should be paper-tested before real-money use. The existing learning model still learns 15/30/60-second Coinbase *price direction*, not this target-side model; no fabricated target-model validation is claimed.

### New tests

Run `python -m pytest -q`. Coverage includes selection of four 15-minute series, replacing an expired SOL contract, not inheriting a previous strike, using only pre-start observations for the opening estimate, correct comparator orientation, time-dependent movement scale, stale-data WAIT, missing-reference WAIT, and a DEMO API/HTML smoke test. The project also passes `node --check static/app.js`. The external exchange network was **not** available for an end-to-end live Kalshi test in the build environment.

---

## v1.6 — Restored v1.4 signals, fixed scanner warm-up and faster display

This is a **regression-fix release** for users who observed v1.5's 1-second/3-second scanner stuck on `WARMING UP` while market data kept flowing. It intentionally restores **v1.4's 5-second/15-second signal logic and its 30-second tick/volatility warm-up requirement**. It does not claim that v1.4's historical accuracy has been independently established. Changes affect delivery and diagnostics, not the v1.4 scoring formula.

- **Signal decisions:** The original v1.4 `scalp.py` logic is restored; the 1–3-second flash/entry system introduced by v1.5 is removed. The first reliable 5/15/30-second lookbacks can be calculated from irregular Coinbase trade timestamps; no 1-second trade is required to unblock the scanner.
- **Warm-up clarity:** During the first ~30 seconds of real ticks the scanner shows `WARMING UP` with the amount of observed history. Once sufficient history is present, it shows `SCANNING`, `EARLY WATCH`, `ENTRY CANDIDATE`, or a detailed blocker. If historical minute candles are missing, it specifically says that a volatility baseline is unavailable rather than pretending a signal exists.
- **Speed without changing predictions:** A lightweight WebSocket message can refresh live **price labels** every ~250ms; full v1.4-style indicator/scalp calculations are evaluated approximately every **750ms**, instead of on a 1-second timer. This makes display delivery quicker but cannot cause a 5/15-second indicator to predict a move before the evidence actually exists.
- **Charts:** The browser re-queries fresh minute candles every ~2 seconds while preserving zoom/pan.
- **Kalshi quotes:** The read-only, rate-limit-aware ~2-second public REST snapshot polling from v1.5 remains. Snapshots are not executable quotes and may have repriced before a user clicks. V1.4's quote/entry gates remain; any expired or missing market ticker still blocks an `ENTRY CANDIDATE`.
- **Learning:** v1.4's SQLite observations, labels, versions and models are unchanged. No training data migration or reset is needed. `data/`, `.env`, `.venv` and SQLite files are **not** included in the patch.
- **Testing:** 48 local tests passed, including a demo WebSocket smoke test, restoring original scalp tests and new irregular-tick/faster-display regression cases. External network exchange connectivity was not verified from this environment. **No profitable edge or accuracy improvement has been validated.**

### Install v1.6 over v1.5 on macOS

Stop the running Uvicorn terminal with **Control+C**. Download `QUARTER_v1_6_reliability_patch.zip` to Downloads. Then run:

```bash
cd ~/Downloads/kalshi_crypto_signal_dashboard
mkdir -p data
# Backup your training data first (when using the default DATABASE_PATH):
cp data/dashboard.sqlite3 data/dashboard.sqlite3.pre-v16.backup 2>/dev/null || true
unzip -o ~/Downloads/QUARTER_v1_6_reliability_patch.zip
source .venv/bin/activate
set -a; source .env; set +a
python -m uvicorn dashboard.main:app --host 127.0.0.1 --port 8765
```

Visit <http://127.0.0.1:8765> and use **Command+Shift+R**. If you configured a custom `DATABASE_PATH`, back up that file instead. Don't delete the `data/` folder or re-create your virtual environment. Stopping the server only pauses collection; saved observations persist across restarts.

To customize (optional), add these to your existing `.env`:

```ini
FAST_PUSH_SECONDS=0.25        # lightweight price labels only, not analysis
ANALYSIS_PUSH_SECONDS=0.75    # full baseline signals (0.5–2 seconds allowed)
KALSHI_QUOTE_SECONDS=2.0      # public REST snapshot polling, can throttle
```

### Troubleshooting

1. Visit `/health` or `/api/state`: if feed status is `LIVE` and `ticks_processed` increases, the backend is receiving trades. If prices on screen do not move but the API does, hard-refresh the browser and check its developer console for WebSocket errors.
2. Scalp Radar needs ~30 seconds of real tick history and a completed-minute volatility baseline. **No live trades** or a missing REST warm-start prevents actionable calls; the blocker describes which data is unavailable.
3. `EARLY WATCH` does not require Kalshi contract quotes, but `ENTRY CANDIDATE` requires an active market ticker and appropriate fresh bid/ask. An expired manually configured market still needs an active successor contract.
4. `WAIT` for the **official settlement prediction** is separate from Scalp Radar. Coinbase prices are not the CF Benchmarks settlement index.

---

## NEW in v1.4 — Adaptive learning and early forecasts

**The program now saves, learns, and forward-tests** price-direction features. It is still a research dashboard, not an automatic trading bot, and it does not promise profitable scalps.

**Install the small patch on your existing v1.3 Mac installation** without removing your settings, history or virtual environment:

1. Download `QUARTER_v1_4_learning_patch.zip` into `~/Downloads`.
2. Stop the running Uvicorn server with **Control+C**.
3. Run:

```bash
cd ~/Downloads/kalshi_crypto_signal_dashboard
unzip -o ~/Downloads/QUARTER_v1_4_learning_patch.zip
source .venv/bin/activate
set -a; source .env; set +a
python -m uvicorn dashboard.main:app --host 127.0.0.1 --port 8765
```

4. Open `http://127.0.0.1:8765` and hard-refresh with **Command+Shift+R**.

**How it works:** Every ~60 seconds in `MODE=live`, each healthy cryptocurrency stream generates a frozen micro-momentum, volatility, and peer-market feature snapshot. Fifteen, thirty, and sixty seconds later, QUARTER labels it using *actual later Coinbase ticks*. A regularized statistical model trains only on older time blocks and gets scored on later held-out blocks. Every ~20 minutes, it tries an updated fit. The **Early Forecast Lab** shows a 15s/30s/60s UP, DOWN, or WAIT, model status, number of observations, held-out metrics, and real forward results. Raw model scores **are not calibrated win probabilities**.

- Data and model versions persist in the existing `DATABASE_PATH` SQLite database, through server restarts.
- The first training/validation attempt needs at least 24 distinct 15-minute blocks with healthy observations, roughly **six hours**. This is a minimum, not a guarantee of sufficient data or a model passing validation. Before qualification, Scalp Radar v1.3 continues operating while the ML panel collects evidence.
- `SHADOW` means **research-only, validation not passed**. `QUALIFIED` means a particular time horizon passed the declared chronological screening checks; this does not establish a profitable strategy. At least one horizon must qualify for a model run to be qualified.
- Fresh qualifying 15s or 30s model forecasts may **veto** conflicting scalp entry candidates. They do not create orders or override the strict Kalshi settlement call.
- If fresh, exact-ticker public Kalshi quotes are available, the app saves the original ask and compares it to later best bids at the same horizon. These are gross, indicative marks only; no fees, executable sizing, or actual fills are claimed.
- The database tracks model prediction and observed outcomes separately, with an Inspect observations disclosure; REST endpoints `/api/learning/stats` and `/api/learning/history?limit=30` expose the audit.
- New configurable environment settings (optional; built-in defaults): `LEARN_SAMPLE_SECONDS=60` and `LEARN_RETRAIN_SECONDS=1200`. The `LEARN_SAMPLE_SECONDS` minimum is 60 seconds to avoid pretending overlapping samples are independent.
- Requires Python **3.11+**, compatible with the Python 3.12 environment used for the previous Mac installation. No new pip dependency is needed compared with v1.3.
- **Test results:** 41 tests passed, including independent historical holdout, no future-data leakage, stale/incorrect ticker rejection, SQLite persistence and the existing API demo smoke tests. The build environment cannot test external exchanges live; please verify real feed availability locally.

See [LEARNING_METHODOLOGY.md](LEARNING_METHODOLOGY.md) for exact features, cutoff logic, validation criteria, limitations, and schema. **The key distinction:** predicting a Coinbase spot move is not the same as earning money by buying a Kalshi contract at its ask and selling at a later bid.

---

A runnable, **read-only decision-support application** for BTC, ETH, SOL, and XRP. FastAPI streams analysis approximately every second; the browser renders candlesticks and transparent directional evidence. No orders, passwords, account logins, wallet connections, or trading functionality are present.

**Status:** v1.7 automatic contract/proxy and target radar + v1.6 delivery fix + restored v1.4 Scalp Radar and Adaptive Learning + v1.2 baseline + working DEMO mode, verified via local API smoke tests and unit tests. The public Coinbase and Kalshi integrations follow published API documentation but **could not be tested against the real exchanges in the build environment** because external DNS/network access was blocked. This is a research tool, not a validated profitable strategy. Exact Kalshi settlement calculations remain dependent on contract-specific rules and feeds.


## NEW in v1.3 — Scalp Radar (fast, read-only price-shift research)

This panel is **separate from the Kalshi YES/NO settlement forecast**. It aims to identify developing spot-price moves sooner than the old 1m/3m EMA-based technical lean. Faster does **not** automatically mean more predictive. It may give more false starts, and it has **no verified profitable backtest**.

- Uses 5-second and 15-second returns and acceleration measured from real Coinbase exchange ticks. Requires at least 30 seconds of past ticks and measured completed-minute volatility; signals are not fabricated during warm-up.
- Shows **SCANNING** (no shift), **EARLY WATCH** (a still-young micro-shift), **ENTRY CANDIDATE** (fresh Kalshi bid/ask and conservative spread/time criteria), and **MOVE UNDERWAY / CHASE RISK** (detected too late to claim it is an early call). `ENTRY CANDIDATE` is a heuristic watch flag, **not a calibrated probability, a positive-expected-value claim, or a command to buy**.
- Does *not* wait for EMAs or RSI to confirm, precisely to surface potential early turns. The alert can be wrong or too short to act on; no automated execution is performed.
- Reads live **public Kalshi GET /markets/{ticker}** quote snapshots (roughly every 5 seconds for each configured active ticker). Displays actual publicly quoted **YES/NO ask to buy and bid to sell**. Quotes are never used after they are stale (9 seconds), after rollover, or for a different ticker.
- Quote-based candidates need an active market ticker, available rules, at least 90 seconds left, under a 6-cent quoted spread, an ask in the 10–83¢ scouting range, and accelerating motion. These thresholds are illustrative, **not empirically optimized**. A missing quote or competing market signal shows the underlying early WATCH without pretending a viable entry.
- **Manual position tracker:** after you actually place a trade on Kalshi yourself, enter your filled contract price in cents, YES/NO side, contract count, a price-change target in cents, a stop-watch level in cents, and optionally your actual estimated total round-trip fee per contract. A recent top-of-book bid produces an *indicative*, before-fee cash-out mark. The tracker flags TP, stop, reversal, and too little time; it never sells or submits orders. Estimates are **not executable size-weighted prices**; the user must verify actual fill quotes and liquidity on Kalshi.
- A tracked position is keyed to its **specific Kalshi ticker**, never automatically moved to the next 15-minute contract when that market expires. Tracker state lives **only in your browser's localStorage**, not in the backend or Kalshi account. Clicking stop tracking only clears that local display, not the Kalshi position.
- **Forward-only research audit:** stores original early watch/candidate events in SQLite and records Coinbase-price follow-through after 30 and 60 seconds, and if available the then-current public Kalshi best bid. The evaluation panel shows observed counts and rates, not fabricated accuracy. Underlying direction is **not** a Kalshi cash-out, and even positive bid-minus-ask excludes fees and executable-size depth. Many signals can come from the same window and are not statistically independent.

**Why the old signal felt late:** the original baseline required 1-minute returns, longer trends, EMA agreement, 25 closed candles, and market-specific gates. Those are deliberately conservative and lag turning points. Scalp Radar instead looks for a genuinely *new* 5–15-second shift, warns when the move has aged past ~25 seconds, and allows an independent early price outlook even when official settlement data is unavailable. A 5-second REST Kalshi snapshot can still lag a rapidly repricing contract, so never assume the quote is still available when you click.

**Important distinction:** Kalshi 15m relative-price markets typically compare two 60-second CF Benchmarks index averages. Coinbase USD ticks are a useful but imperfect proxy. The scalp panel does **not** model final CF Benchmarks settlement, and it never promotes a technical score to calibrated winning odds. Best-ask/best-bid is not a guarantee of a fill; slippage, maker/taker fees, and available size can erase a small scalp gain. For actual Kalshi fee rules check [Kalshi's current fees](https://help.kalshi.com/en/articles/13823805-fees).

### Update an existing v1.2 Mac install (recommended)

Download `QUARTER_v1_3_scalp_patch.zip` into `~/Downloads`, stop the old server with Ctrl+C, then:

```bash
cd ~/Downloads/kalshi_crypto_signal_dashboard
unzip -o ~/Downloads/QUARTER_v1_3_scalp_patch.zip
source .venv/bin/activate
set -a; source .env; set +a
python -m uvicorn dashboard.main:app --host 127.0.0.1 --port 8765
```

Reload **http://127.0.0.1:8765** with Cmd+Shift+R. The patch overwrites only source, styles, README, and tests. It does **not** include or remove `.env`, `.venv`, SQLite files, or user-generated data. The new audit table is created in the existing SQLite database automatically at startup.

### Public reference documentation

- [Kalshi GET Market](https://docs.kalshi.com/api-reference/market/get-market) — publicly reported YES/NO bid and ask snapshots, sizes and market rules.
- [Kalshi crypto market settlement source](https://help.kalshi.com/en/articles/13823838-crypto-markets) — CF Benchmarks and special 15-minute average-comparison rules.
- [Kalshi cash-out and quote/depth limitations](https://help.kalshi.com/en/articles/13823844-portfolio-balances-and-positions).
- [Kalshi fee details](https://help.kalshi.com/en/articles/13823805-fees).

## Quick start (Python)

Requires Python **3.11+**, internet access for LIVE market data. A self-contained Canvas candlestick/volume fallback works without the TradingView CDN.

```bash
cd kalshi_crypto_signal_dashboard
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
cp .env.example .env
# For the first run: edit .env and set MODE=demo
mkdir -p data
set -a; source .env; set +a     # Windows: set equivalent environment variables
uvicorn dashboard.main:app --host 127.0.0.1 --port 8000
```

Open **http://127.0.0.1:8000/** in your browser.

To run **LIVE**, edit `.env` to `MODE=live`, reload the variables, and restart the server. Live mode connects only to public market-data endpoints and does not need crypto exchange or Kalshi credentials. Initial Coinbase historical candles should appear as soon as REST warm-up completes; 15-second and 60-second indicators will become available after real ticks accumulate.

To run **REPLAY**, first record live ticks, then restart with `MODE=replay` and the **same** `DATABASE_PATH`. Replay speed is controlled by `REPLAY_SPEED=5` (5×, for example). Replay uses only previously recorded live samples, in chronological order; it does not fetch future data. Replay of sampled ticks is lower fidelity than the original full live feed.

### Docker Compose

```bash
cp .env.example .env
# Set MODE=demo or MODE=live and DATABASE_PATH=./data/dashboard.sqlite3
mkdir -p data
docker compose up --build
```

The port is bound to `127.0.0.1` by default. Do not expose the server publicly without authentication and HTTPS. This application is designed as a locally run research tool.

### Test suite

```bash
python -m pytest -q
node --check static/app.js  # optional JS syntax check (Node.js installed separately)
```

Local verification: **19 tests passed** for v1.2. Additional tests and local API smoke checks are included in this project. There was no live exchange-network test.

## How to use

1. Open the dashboard to see live prices, candlesticks, recent 1-minute returns, normalized relative strength, aligned rolling correlations and data health. The selected asset's current directional evidence is displayed even when no Kalshi target is available.
2. Click **+ Market target**. To load a real Kalshi market, use **Look up** with its **exact ticker**; or use **Discover** for candidate series. For 15-minute CF Benchmarks paired-average contracts, the opening 60-second index average is NOT a fixed strike or the opening Coinbase tick. The app leaves the target blank when Kalshi metadata does not provide the reference average. It keeps providing a technical UP/DOWN price lean, not a Kalshi settlement call.
3. Enter the actual target, **start time, observation/cutoff time, comparator, settlement method and settlement source**. Trading close is a separate optional field. A Kalshi **close** is *not* assumed to equal its settlement observation. For averaging or special formulas, the engine continues to output **WAIT** until a valid model exists.
4. Read the contract and, if all context is accurate, check the **user-confirmed settlement rules** checkbox. This is your confirmation, not independent source verification by the app. Without confirmation, all outcome calls remain **WAIT**.
5. A qualifying call must pass data freshness, sample warm-up, cross-market availability, target-distance, score, cutoff time and signal persistence rules. Otherwise the reason for **WAIT** appears directly in the cards.
6. Open **Recorded predictions** to inspect immutable calls; switch to **Evaluation** for official-resolution-based metrics. A running server stores real prediction snapshots and selected price ticks in SQLite. DEMO/REPLAY are excluded from real evaluation.

Note: Price direction, settlement outcome and market value are three distinct quantities. An asset may be rising but still likely to finish below its target. The initial version intentionally declines to provide a numerical settlement probability without a calibrated model.

## Architecture

```text
Coinbase Exchange REST /products/{pair}/candles (warm start, 1-minute)
         + WebSocket ticker / heartbeat (real-time BTC/ETH/SOL/XRP USD)
                         |
                    AssetState
          [prices, live ticks, UTC candles, data health]
                         |
      rolling_features() + cross_asset_features()
                         |
              deterministic baseline model
                [UP / DOWN / WAIT]
                         |
        +----------------+----------------+
        |                |                |
  FastAPI /ws      SQLite snapshots      Kalshi read-only API
  JSON each ~1s     + sampled ticks       ticker lookup / discovery
        |                                  + official-resolution polling
        v
 Responsive HTML/CSS/JS + pinned TradingView Lightweight Charts 5.2.1
```

A no-build JavaScript frontend replaces the suggested React build to minimize setup and support a single-server local deployment. The source is structured by backend responsibility (`feeds.py`, `features.py`, `engine.py`, `markets.py`, `models.py`, `db.py`, `main.py`). FastAPI's WebSocket broadcasts a common immutable snapshot to connected browsers. No separate client key is required. The frontend prefers a pinned TradingView CDN asset and carries the required attribution, but automatically falls back to its built-in interactive Canvas candlestick/volume chart when that library is unavailable.

### Current data-provider documentation (verified November 7, 2026)

| Purpose | Public endpoint / documentation | Implemented |
|---|---|---|
| Coinbase ticker, best bid/ask, last size and trade ID | [`wss://ws-feed.exchange.coinbase.com`](https://docs.cdp.coinbase.com/exchange/websocket-feed/overview) — public `ticker` + `heartbeat` subscriptions, message formats in [channel docs](https://docs.cdp.coinbase.com/exchange/websocket-feed/channels) | Yes |
| Coinbase 1m historical OHLCV | [`GET /products/{product_id}/candles`](https://docs.cdp.coinbase.com/api-reference/exchange-api/rest-api/products/get-product-candles) — granularity 60 seconds, max 300 candles per request | Yes |
| Verified Coinbase USD pairs | [Coinbase Exchange markets directory](https://exchange.coinbase.com/markets) lists `BTC-USD`, `ETH-USD`, `SOL-USD`, `XRP-USD` | Yes (four pairs) |
| Kalshi market metadata and rules | [`GET /markets/{ticker}`](https://docs.kalshi.com/api-reference/market/get-market) | Yes, no automatic rule certainty |
| Kalshi public candidate discovery | [`GET /series`](https://docs.kalshi.com/api-reference/market/get-series-list), then [`GET /markets?series_ticker=...`](https://docs.kalshi.com/api-reference/market/get-markets) | Best effort |
| Kalshi official settled results | Read-only `GET /markets/{ticker}` with `status=settled` and non-provisional `result` | Yes, polling at configurable low rate |
| Calibrated Kalshi outcome price / valuation | Requires verified settlement oracle, validated historical data, exact fees and executable quotes | **Not implemented** |

**Limits and redistribution:** The application is intended for one person's local read-only analysis. Provider permissions, redistribution terms, request weights, and access can change. It uses one shared WS connection and four concurrent REST warm-up requests, and does not continuously poll historical candles. Consult current provider terms before any public deployment. Provider secrets, should they ever be needed by a different adapter, must remain server-side.

**Provider mismatch:** Coinbase USD is **not** Kalshi's settlement feed. Even if both quote USD, near-threshold calls are disabled unless the user specifically verifies that the official settlement source is the exact Coinbase USD feed. The engine is *not* a Kalshi oracle, and the automatically retrieved market ticker/rules never override the user's reviewed comparison and observation time.

## Features and methodology

The core engine is deterministic. All features are computed from observations no later than each analysis timestamp. It uses:

- **Recent live tick momentum:** 15s, 30s, 60s, 3m, 5m, and 15m returns, returning `null` until enough time-indexed tick history exists.
- **Trend group:** 8/21 EMA alignment using completed 1-minute closes, together with current price.
- **VWAP proxy:** a 20-minute volume-weighted average of Coinbase **candle closing prices**. This is not true trade-level VWAP, and is labeled a proxy.
- **Exhaustion:** RSI(14), treated as a caution at extremes, not a reversal guarantee.
- **Volatility:** population standard deviation of trailing log 1-minute returns (up to 40), plus ATR(14) calculated from completed 1-minute bars. Gap from target is scaled by volatility and square root of remaining time.
- **Volume:** 1-minute bar volume relative to the trailing baseline, **only** when the relevant bars all came from the Coinbase REST source. Ticker batching makes locally synthesized volume incomplete.
- **Cross-market agreement:** other assets' 60-second momentum and rolling Pearson correlations on synchronized **completed** 1-minute log returns (up to 60), min 20 aligned return points.
- **Relative strength:** five-minute percent change divided by an estimated five-minute standard deviation from one-minute returns.

A positive/negative signed evidence score aggregates **feature groups** (at most one contribution per group): live momentum up to 30, trend 28, candle-close VWAP proxy 10, cross-market agreement 24, RSI caution 4. Final **evidence strength** is absolute signed magnitude capped at 100. **It is not a probability, accuracy percentage, or model certainty.** Directional action requires alignment with the asset's current side of its target and three consecutive qualifying evaluations; otherwise WAIT.

**WAIT causes:** unknown target; unconfirmed or non-spot rules; insufficient historical candles or tick history; stale or disconnected feeds; missing peer confirmation; too-close-to-threshold price; disagreement between current target side and price trend; too little cutoff time; score below the configured threshold; and material reference-feed mismatch.

The app ranks **Clearest directional setup** only among currently qualifying actions; it does **not** rank by implied betting value. YES/NO preference is not emitted on WAIT; the separate `baseline_preference` records which side the current Coinbase price would imply if it were a valid settlement comparison.

### Persistence and evaluation

- The `predictions` table is insert-only; previous signals and feature snapshots are never rewritten.
- `outcomes` is a separate table. An outcome only counts toward official accuracy if a real Kalshi ticker is `settled` with a non-provisional YES/NO result from the public read API.
- Models are evaluated chronologically: at each 1m/5m/10m lead-time bucket, choose the closest recorded prediction per asset + market window. This prevents one-second correlated updates from masquerading as independent successes.
- Reports include official-sample directional coverage and accuracy, current-side-of-target baseline, per-asset performance, per-lead-time performance, evidence buckets and WAIT rates. A report with zero official resolutions displays **no accuracy** rather than inventing an outcome.
- Demo/replay predictions cannot enter real prediction history.
- Future model calibration must use chronological development, calibration and holdout sets, with Brier/reliability metrics only once defensible probabilities exist.

### Security and reliability

- No trading API or wallet access, no order routes, no account keys, no funds access.
- Only predetermined Coinbase and Kalshi HTTPS/WSS hosts are accessed server-side.
- Manually entered URLs are validated to HTTPS `kalshi.com` only and are never fetched server-side.
- UTC internally, local timestamps in the browser; numeric market comparisons use Python `Decimal`.
- Coinbase websocket reconnects with exponential backoff + jitter; duplicate/out-of-order events and invalid prices are rejected. Gaps are flagged but ticker batching may legitimately skip sequence numbers.
- Settings control feed staleness; stale/reconnecting feeds immediately disable directional calls. FIFO buffers and candle history are bounded. The SQLite DB uses WAL and survives restarts.
- Browser alerts are opt-in, permission-controlled, per-asset filtered, deduplicated, and have configurable cooldown, quiet mode and optional sound. They are not orders.

## Known limitations / roadmap

These are deliberate, visible limitations rather than hidden mock features:

1. **No calibrated probability** — data collection and honest chronological evaluation must precede any claimed YES/NO probability. Technical scores must not be interpreted as win likelihood.
2. **Settlement source not ingested** — there is no CF Benchmarks/Kalshi settlement-price feed. Near-threshold Coinbase proxy signals are blocked. Averaging and other non-spot settlement formulas always WAIT, even if averaging start is configured.
3. **No automated contract-rule parser** — exact threshold, averaging, comparison and observation must be reviewed. Kalshi discovery is candidate-only and may return no market; manual configuration is the supported fallback. Automatically discovered series identifiers are not hard-coded.
4. **Incomplete streaming tick volume** — `ticker` can batch matches; the current 1-minute live candles are *partial local aggregations*, and older completed historical candles come from Coinbase REST. Live bar volume should not be used for high-precision order-flow conclusions.
5. **No order-book depth/lead-lag model/Nasdaq adapter yet.** Current cross-market analysis uses historical synchronized correlation and relative strength, not a claim that BTC always leads altcoins.
6. **No trading cost, spread-adjusted value, fees, or live Kalshi executable quote calculations.** Optional YES/NO asks are stored as user-provided context only; no profitability claims are generated.
7. **Chart overlays** include candlesticks, volume, target line, separate contract-window progress/cutoff bar and prediction markers (when the chart library loads). Price-chart background shading and exact vertical cutoff annotation are not implemented. Zoom, pan and crosshair are available in Lightweight Charts and the built-in Canvas fallback.
8. **Replay** uses recorded downsampled tick events (default every 5 seconds per asset) and therefore cannot recreate tick-by-tick order flow. A later release could persist every trade or maintain compact binary compressed tapes.
9. **Testing** covers deterministic calculations, domain rules, provider message parsing, persistence and local demo/API smoke, but an independent live network-integration test is required on a computer with exchange access.
10. **Desktop/mobile frontend** is responsive, but it is a locally served app, not a mobile push-alert service.

The highest-priority extension is acquiring the exact Kalshi settlement-reference feed and a sufficient chronological history to validate probabilities under actual contract rules.


## v1.1 — Automatic window refresh and transparent directional outlook

- **15m price outlook** is always displayed independently from a Kalshi settlement call after feed/history warm-up. This is an uncalibrated UP/DOWN/NEUTRAL *technical lean* about price direction, not the chance of YES/NO settlement or an instruction to trade. A stale feed disables it.
- **Market-specific UP/DOWN** still requires a verified and active contract, enough data, target/volatility separation, and three stable observations. It is allowed to remain **WAIT** when those requirements fail.
- **Expired market contexts are never rendered as active**; the previous target is removed from the live price chart. Kalshi public series/market metadata is checked periodically (`KALSHI_REFRESH_SECONDS`, default 45). When a candidate for the same series is returned with a usable strike, the dashboard updates its current market context with **unverified** settlement semantics. Automatic carries of user-reviewed rules require the explicit Auto-follow checkbox, an exact series + rule-text match, an available strike and the prior exchange-close-to-observation offset. If any check fails the market remains unconfirmed/WAIT; no fabricated reference target or settlement observation is used.
- You can enter a specific Kalshi ticker via **+ Market target → Look up**, verify the displayed target/observation/settlement rules, check **confirmed**, and optionally check **Auto-follow**. Exact target should come from Kalshi (not live Coinbase spot).
- A newly discovered Kalshi market may lack `floor_strike`, reliable observation time, or a stable rule text. In that case auto-setup cannot issue market calls, and the dashboard will say so. The always-visible price outlook still works. An exchange's close time is not automatically guaranteed to be the price observation time.
- Existing `.env` can override refresh cadence. For quick rollover testing, `KALSHI_REFRESH_SECONDS=30` is reasonable; production should honor Kalshi documented API rate limits.

**Upgrade existing installation:** replace the app files but retain your `.env` and SQLite database. After copying, stop Uvicorn and restart. If `.env` already has `KALSHI_REFRESH_SECONDS=180`, change it to `45`.


## v1.2 — Fix for `Cutoff must be after market start` and 15-minute Kalshi averages

This fixes the specific error seen with ticker `KXSOL15M-26NOV070730-30` on November 7, 2026:

- **Bad old import:** `start_at=2026-11-07T12:15:00Z` and `cutoff_at=2026-11-07T12:15:00Z` were identical, while `trading_close_at=2026-11-07T12:30:00Z`. The old form did not replace `cutoff_at` when loading a new Kalshi ticker.
- **Correct window for this contract, from the supplied rules:** observation compares the minute before **7:15 AM EST** with the minute before **7:30 AM EST** (12:15 to 12:30 UTC). The updated lookup initializes the cutoff from exchange close and marks it a **draft** requiring contract-rule review. Contract close is **not universally identical** to settlement observation; always read the rules.
- **Correct comparison:** the words “is at least” mean `gte`, i.e., the closing 60-second average is **greater than or equal to** the opening 60-second average.
- **Correct method:** a pair of *CF Benchmarks SOLUSDRTI* minute averages (`paired_averages`), not `spot`. The opening index average is not generally provided as a static `floor_strike`; the updated frontend clears the old target on a new ticker lookup and allows a blank target for a ticker-backed paired-average market.
- **Rollover behavior:** the server tracks the next open contract by the Kalshi-returned series ticker when it can, even if there is no `floor_strike`. It does **not** carry forward the last contract's reference target. If there is no supported reference target, the market-specific signal remains WAIT and the separate rolling **15m technical lean** keeps updating.
- **Visibility:** four asset cards show the current 15m technical UP/DOWN/NEUTRAL lean prominently, and **separately** label the Kalshi outcome call. This is not a statistical probability, a validated forecast, or a recommendation to buy contracts.

**Remaining limitation:** official Kalshi 15-minute settlement outcome prediction still cannot be evaluated accurately without the opening and closing *CF Benchmarks* one-minute reference index data and a validated comparison model. Even if the user types an opening reference value, the existing engine deliberately abstains on `paired_averages`, since it does not ingest the official settlement feed. Kalshi's [Crypto Markets explanation](https://help.kalshi.com/en/articles/13823838-crypto-markets) describes these minute-average rules. This version only supplies an uncalibrated technical direction lean in addition to its market metadata.

### Upgrade your existing Mac installation (preserve data/settings)

**Use the small patch ZIP** `QUARTER_v1_2_patch.zip` (available separately). The patch contains only changed code, tests and documentation, with no `.env`, virtual environment or database. Stop the running server with **Control+C**, open Terminal and run:

```bash
cd ~/Downloads/kalshi_crypto_signal_dashboard
unzip -o ~/Downloads/QUARTER_v1_2_patch.zip
source .venv/bin/activate
set -a; source .env; set +a
python -m uvicorn dashboard.main:app --host 127.0.0.1 --port 8765
```

Refresh your browser at **http://127.0.0.1:8765**. When applying the patch, ensure you have saved `QUARTER_v1_2_patch.zip` to `~/Downloads` first; otherwise adjust the path. No `pip install` is needed for this change if the original application already runs.

For the optional full source ZIP, copy its **individual files/directories** over the old project but preserve your own `.env`, `data/` and `.venv/` directories.

### Added tests

The v1.2 suite now has 19 passing local tests, including exact reproduction of the rejected timestamps, recognized `gte` paired averaging from the user-supplied Kalshi rules, nullable opening targets, a no-guess rollover with the former `$89.8598` target, and REST validation of contract context. The real Coinbase/Kalshi network integrations still require live verification on the user's Mac.
