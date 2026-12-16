# QUARTER v1.4 — Adaptive Early-Forecast Methodology

## Objective and limits

Forecast **future Coinbase USD spot-price direction** over the next **15, 30, and 60 seconds**, early enough that slower confirmation indicators need not have aligned. The forecast is **not** a calibrated probability that a Kalshi contract will settle YES/NO and is **not** a fee-adjusted Kalshi scalp strategy. The application is read-only; it never places, cancels, or sells orders.

## What it saves

**Only `MODE=live` contributes training data.** The existing SQLite database is preserved. Every ~60 seconds per asset, after sufficient genuine live ticks, completed-minute realized volatility, and at least two fresh peer feeds are available, QUARTER freezes a timestamped observation:

- Asset and observed Coinbase price, clock time, optional current Kalshi market ticker.
- Eight causal features: volatility-normalized 5s, 15s, 30s, and 60s returns; 5s acceleration; 15s normalized peer mean and peer breadth; realized-volatility regime.
- Optional **fresh** public Kalshi bid/ask snapshot for the exact currently active ticker, when supported and available.

Its latest data feed should remain connected. If a symbol is stale, future-dated, missing 60s history, or has fewer than two fresh peers, no sample is recorded for that symbol. Feature snapshots are insert-only. REPLAY/DEMO never train this model.

## Labeling is strictly after the forecast

At `observation_time + 15s`, `+30s`, and `+60s`, the engine waits for the **first subsequently timestamped Coinbase tick** within the next eight seconds. An absent timely tick becomes `MISSING`, not a guessed or interpolated price. The implemented flat threshold is **0.5 basis points** (0.005%, absolute log-return 0.00005). Such outcomes are labeled `FLAT`; they are **excluded** from binary UP/DOWN model fitting and reported separately. Only future, actually observed prices can be used to label past predictions.

For Kalshi, the app independently compares the original *buy ask* against the **later sell bid** for the **same ticker and side**, requiring a new fresh quote and at least one contract displayed at that bid. The gross mark can be positive or negative. Missing/stale quotes are excluded. No fees, slippage, or market impact are calculated; it is not a guaranteed sell price or a trading return.

## Training, held-out validation and promotion

- Fixed type: small regularized logistic regression fitted deterministically in pure Python. No external ML package or pretrained model is required.
- Each horizon is fitted independently. Feature standardization parameters are fitted **only** from the training period.
- Samples are grouped into chronological UTC **15-minute blocks shared across all assets**. The **latest 8 blocks** are validation, earlier blocks training. At least **16 earlier blocks** must exist; there must be ≥160 training observations and ≥24 asset×window observations in validation.
- Training samples cannot have a future outcome reaching across the first validation block. Validation metrics select **one earliest forecast per asset per 15-minute block** so nearby updates do not artificially inflate the sample size.
- Validation compares against a constant majority-class baseline and a simple 15-second momentum-following baseline. A single horizon qualifies only if its held-out accuracy is ≥55%, beats **both** baseline accuracies by at least 3 percentage points, and improves on the majority baseline Brier score by at least 0.005.
- A model run is `QUALIFIED` if **at least one horizon** passes these preregistered checks. Each horizon is marked qualified separately. Otherwise outputs stay `SHADOW` and are research-only. Passing historical validation does not ensure future success or profitable trading.
- Data collection is continuous; a fit is attempted roughly every 20 minutes (`LEARN_RETRAIN_SECONDS=1200`). A newly fitted model is saved with parameters, version and per-horizon validation metrics. The latest run determines the current model. Models older than 24h cease to influence scalp-entry filters, even if they previously qualified.
- **Crucially:** even a qualified horizon's logistic score is **uncalibrated** and is not shown as a true win probability. A raw score >55/100 emits a research UP lean, <45/100 DOWN, otherwise WAIT. The fixed thresholds were not tuned from the user's historical dataset.
- A fresh qualified 15s or 30s model (fastest qualified first) can *veto* an opposing existing Scalp Radar `ENTRY CANDIDATE` or explain agreement. It does not create or execute a new Kalshi order.

The very earliest model training attempt typically requires **around six hours of complete market observation**, not six hours of browser uptime alone. Missing feeds, restarts and incomplete price history may extend this. A model may keep failing validation indefinitely if no reliable predictive edge exists. It cannot be promised to improve with time.

## Online forward scoring

Original out-of-sample model forecasts are logged at the time the observation is frozen, and later linked to future labels without replacing the original forecast. After deployment, the system reports independent-per-asset/window directional accuracy and raw Brier score; it separately reports available Kalshi bid-versus-earlier-ask marks. It never counts repeatedly overlapping 1-second checks as independent victories.

Keep the server running on the user's Mac to gather new evidence. QUARTER does **not** run remotely when the local server is stopped. Websocket frontend disconnect does not interrupt the backend if Uvicorn remains running. Back up `./data/dashboard.sqlite3` and its SQLite WAL files using SQLite backup tools while running, or copy database files after gracefully stopping the server.

## Storage schema

- `learning_samples`: immutable observation and feature vector.
- `learning_labels`: later observed outcome, flat or missing, keyed by sample+horizon.
- `learning_entry_quotes`: initial public Kalshi quote for a matching ticker when available.
- `learning_quote_marks`: later quote observation, keyed by sample+horizon+side.
- `learning_models`: append-only versioned model runs and held-out diagnostics.
- `learning_forecasts`: issued model scores, recorded before outcomes arrive.

Endpoints: `/api/learning/stats` and `/api/learning/history?limit=30` are read-only. A dashboard disclosure shows recent recorded observations and label states.

## Additional limitations

1. Coinbase's 5s/15s micro-movements can be noise, affected by spread and market microstructure. A model that predicts them successfully may still have **no** tradeable Kalshi edge.
2. Kalshi's 15-minute crypto contracts often use **CF Benchmarks one-minute average comparisons**, which this early-spot model does not calculate. The existing strict market-specific call remains WAIT when its required reference feed is unavailable.
3. A quote can update between the 5s public snapshots; all bid marks are indicative and not size-weighted fills. Exact fee formulas and a liquidity-aware fill estimator have not been added.
4. Past and future market regimes can change. The short chronological validation is only a minimum screening gate, not an independent long-run scientific backtest or calibrated probability evaluation.
5. Data is kept locally with no scheduled pruning. Long-running installations should periodically archive SQLite history and monitor storage.
6. Live Coinbase/Kalshi exchange connections cannot be exercised in this build environment; 41 deterministic and local HTTP tests pass. Verify real exchange connectivity and timestamps on the user's machine.
