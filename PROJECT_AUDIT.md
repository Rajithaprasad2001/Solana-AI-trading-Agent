# Project Audit: Solana AI Trading Agent

- **Audit date:** 2026-12-07
- **Scope:** every file in `solana-ai-trading-agent/` (15 Python files with 6,790 lines, 8 CSV files and 1 model file)
- **Method:** I read each module and traced how data moves between them. I also inspected the data files, the column names saved in the model and the local tooling.
- **Verdict:** early prototype, maturity about **4/10**. The modules cover the right areas, but the live pipeline does not run end to end. The only profitability numbers in the repo are in-sample, and the code that produced them is gone.

---

## 1. Existing architecture

```
solana-ai-trading-agent/
├── main.py                 hourly loop: live data → features → predict → strategy → risk (display only)
├── live_feed.py            Binance/ccxt OHLCV fetch + feature calc (copy #2 of feature code)
├── data/
│   ├── collector.py        yfinance SOL-USD 1h downloader → sol_usd_1h.csv
│   ├── dataset.py          EMPTY (0 bytes)
│   ├── sol_usd_1h.csv      8,729 rows, yfinance, 2025-09-29 → 2026-09-29
│   ├── sol_features.csv    5,562 rows (training set)
│   ├── live_sol_usdt.csv   200 Binance candles
│   └── live_sol_features.csv 176 rows (live inference input)
├── features/indicators.py  module-level script (runs on import), copy #1 of feature code + target
├── ai/
│   ├── train.py            module-level script, 27 lowercase features → sol_model.joblib (THE model in use)
│   ├── model.py            alternate trainer, all numeric columns (28, capitalised) → same file path
│   ├── trainer.py          EMPTY (0 bytes)
│   ├── predictor.py        loads model + live_sol_features.csv, predicts latest row
│   └── sol_model.joblib    RandomForest, sklearn 1.9.1, ~10 MB
├── strategy/
│   ├── strategy.py         confidence filter (55%) → BUY/SELL/HOLD
│   └── risk_manager.py     fixed 2% SL / 4% TP, 1% risk sizing, 60% confidence filter
├── backtest/
│   ├── engine.py           per-row prediction × future_return (vectorised, in-sample)
│   ├── analyze.py          expects a trade-level CSV that engine.py no longer produces
│   ├── backtest_results.csv          per-row output of engine.py
│   └── backtest_results_backup.csv   597 trades, $1,000 → $42,553 (produced by code that no longer exists)
├── paper/
│   ├── trader.py           PaperTrader class (in-memory, CSV append), not wired into main.py
│   ├── paper_trades.csv    mixed formats (see §4)
│   └── equity_curve.csv
├── gui/app.py              Flask single-file dashboard (1,508 lines, inline HTML/JS), 127.0.0.1:5000
├── requirements.txt        EMPTY
└── .gitignore              present; project is NOT a git repository
```

### Data flow today

```
TRAINING:  yfinance (USD volume) → collector.py → sol_usd_1h.csv
           → features/indicators.py → sol_features.csv → ai/train.py → sol_model.joblib

LIVE:      Binance via ccxt (SOL volume) → live_feed.py → live_sol_features.csv
           → ai/predictor.py → strategy.py → risk_manager.py → console print (no order, no paper trade)

GUI:       sol_features.csv (historical, NOT live) + paper/*.csv → gui/app.py → browser
```

Training and live inference use **different data sources** and **separate copies of the feature code**.

---

## 2. Module status

| Module | Status | Notes |
|---|---|---|
| `data/collector.py` | ✅ Works | Uses yfinance. Its volume units do not match Binance. |
| `live_feed.py` | ✅ Fetch works / ⚠️ features | It keeps the forming (incomplete) candle and duplicates the feature code. |
| `features/indicators.py` | ⚠️ Logic OK, structure poor | Runs at import time, so other modules cannot import and reuse it. |
| `ai/train.py` | ⚠️ Runs | Script only. No purge gap between train and test. Raw price/volume features. |
| `ai/model.py` | ⚠️ Duplicate | Uses a different feature set but writes to the same model path. |
| `ai/predictor.py` | ❌ Broken | See C1 and C2. |
| `strategy/strategy.py` | ⚠️ Works | Its threshold disagrees with the risk manager. |
| `strategy/risk_manager.py` | ⚠️ Works | Fixed % stops. No fees, daily loss or drawdown limits. |
| `main.py` | ❌ Broken | Fails at step 3 (C1). Even if it got further, it never executes a paper trade. |
| `backtest/engine.py` | ❌ Methodologically invalid | See C4. |
| `backtest/analyze.py` | ❌ Broken | It expects `entry_time` and `net_pnl` columns, which engine.py does not write. |
| `paper/trader.py` | ⚠️ Partial | No SL/TP, no fees, state is lost on restart, and the CSV header does not match the existing files. |
| `gui/app.py` | ⚠️ Runs, wrong data | See C6. |
| `ai/trainer.py`, `data/dataset.py` | Empty | |

---

## 3. Critical bugs

**C1. Feature-name case mismatch crashes live prediction.** `sol_model.joblib` was trained by `ai/train.py` on lowercase columns (`open`, `close`, `volume`, …). `live_sol_features.csv` has `Open`, `Close`, `Volume`. `predictor.prepare_features` raises `Missing live features`, so `main.py` aborts at step 3 every cycle.

**C2. Inverted signal mapping.** The labels are `1 = BUY`, `0 = HOLD`, `-1 = SELL`. `predictor.class_to_signal` maps `0 → SELL` and `-1 → HOLD`. A HOLD prediction would therefore open a short, and a SELL prediction would be ignored. (The GUI maps correctly, so the two disagree.)

**C3. Train/live data source mismatch.** Training volume comes from yfinance in USD (about 1.4×10⁸ per bar). Live volume comes from Binance in SOL (about 5×10⁴ per bar). Raw `volume` and `volume_ma_20` are far outside the training distribution at inference time. Raw `open/high/low/close/ema_*/bb_*/atr` are also non-stationary: the price fell from about $210 to about $118 over the training year.

**C4. Backtest is in-sample and not a trading simulation.** `engine.py` predicts on the full dataset, and 80% of those rows were used to train the model. It scores `prediction × future_return_6h` on every bar with overlapping 6-hour holds, no fees, no SL/TP and no position constraint. The $1,000 → $42,553 result in `backtest_results_backup.csv` came from an earlier engine that is no longer in the repo. It cannot be reproduced and should not be trusted.

**C5. Incomplete candle used for prediction.** `fetch_ohlcv` returns the current, still-forming bar as the last row, and the predictor uses `df.iloc[-1]`.

**C6. GUI predictions are meaningless.** The GUI reads the historical `sol_features.csv`, not live data. For features it cannot find (`open`, `close`, `volume`, … because of the case mismatch) it silently substitutes `0.0` and then predicts.

**C7. Label leakage at the split boundary.** The target uses `shift(-6)`. The last 6 training rows have labels computed from prices inside the test period. A purge or embargo gap of at least 6 bars is required.

---

## 4. Technical debt

- **Three copies of the feature pipeline:** `features/indicators.py`, `live_feed.create_features` and the GUI's own handling.
- **Two trainers** write the same artifact. Nothing records which features or version produced the model on disk.
- **Scripts instead of modules.** `indicators.py` and `train.py` execute on import, so they can't be imported or tested.
- **Thresholds disagree.** `MIN_CONFIDENCE` is 0.55 in strategy and 0.60 in risk. Balance is hardcoded to `1000.0` in `main.py`.
- **Paper trading:** `get_equity()` ignores unrealized PnL. Nothing checks SL/TP, there are no fees or slippage, and the position lives only in memory. `paper_trades.csv` mixes an 11-column backtest-style header with rows from the `__main__` demo.
- **No persistence layer.** Everything is CSV files with paths relative to the current working directory, so scripts only work when run from the project root.
- **No tests, no logging** (only `print`), **no config** (constants scattered), and **bare `except:`** in the GUI.
- **No packaging.** `requirements.txt` is empty and there is no lockfile, no venv, and no git history.
- **Model portability.** The joblib pickle is tied to sklearn 1.9.1 and stores no schema metadata.
- **EMA warm-up drift.** Live features come from only 200 candles, so EMA-50 (and the planned EMA-200) will not match values computed on the full history.
- **Label design.** Accuracy is the only metric, with no trading expectancy. Class balance is handled only with `class_weight="balanced"`.

---

## 5. Security review

| Item | Finding | Risk |
|---|---|---|
| API keys | None in the code. ccxt uses only public endpoints. | ✅ Low |
| Order placement | No exchange order code exists anywhere. | ✅ Low |
| Flask | Bound to `127.0.0.1` with `debug=False`. | ✅ Low |
| `.gitignore` | Excludes `.env*`, which is good, but there is no `.env.example`. | Info |
| `joblib.load` | Unpickling runs arbitrary code. That's acceptable only for model files you produced yourself. | ⚠️ Medium. Never load models from untrusted sources. |
| GUI `innerHTML` (lines 1342, 1376, 1394) | Inserts CSV-derived strings without escaping. The data is local, but any future external data path would become XSS. | ⚠️ Low/Medium |
| Dependencies | Unpinned and undeclared, so builds are not reproducible. | ⚠️ Medium |

---

## 6. Environment findings (affect the roadmap)

- System Python is **3.14.4** with **no pip**. `venv` is available. Some scientific wheels, such as xgboost and TA libraries, may lag behind Python 3.14.
- **Node.js and npm are not installed**, but they are needed for the React dashboard.
- **Docker 29.10.1** is installed and the daemon is running. **PostgreSQL is not installed** locally, but it can run in Docker.
- Free disk space is about **6.8 GB** (85% used). Images, `node_modules` and the Postgres volume need roughly 3 to 4 GB, which is tight but workable.

---

## 7. Reusable components (keep and refactor)

- The indicator formulas (Wilder RSI, MACD, Bollinger Bands, ATR, EMA). They are correct and backward-looking.
- The ccxt Binance fetch logic in `live_feed.get_market_data`.
- Time-ordered train/test split logic and feature-schema enforcement via `feature_names_in_`.
- Risk-based position sizing math in `risk_manager.calculate_position_size`.
- The PaperTrader open/close/reversal state machine, as a starting point.
- The 3-class labeling idea (±0.5% over 6h), to be revisited with fee-aware thresholds.

---

## 8. Recommended refactoring roadmap

Each phase ends with tests passing and an update to `DEVELOPMENT_PROGRESS.md`. Legacy files move to `legacy/`; nothing is deleted.

| Phase | Deliverable | Exit criteria |
|---|---|---|
| **0. Safety net** | `git init` plus a first commit of the current state. Python venv, `pyproject.toml` with pinned dependencies, `.env.example`. | The current state is reproducible and can be rolled back. |
| **1. Audit** | This document. | Done. |
| **2. Critical fixes** | Fix C1, C2, C5 and C7 in place in the current code, plus pytest regression tests for each. | `main.py` completes one full cycle against live Binance. |
| **3. Data service** | `app/data/`: ccxt client with retry and rate limiting, candle validation, dedup and gap detection, UTC timestamps, closed-candle-only reads, Parquet cache, all timeframes. Training data switches to Binance. | Unit tests with fixture candles. Historical backfill for 1h ≥ 2 years. |
| **4. Features** | A single `app/features/` pipeline that is pure, importable and versioned. Scale-free features (returns, ratios, z-scores, EMA distance %, ATR %, ADX, momentum, volume z-score). Feature schema JSON. | Test that training and live features produce identical values on the same candles. Look-ahead tests (truncation invariance). |
| **5. ML engine** | `app/ml/`: Logistic Regression baseline, RandomForest, XGBoost. Purged chronological train/validation/test splits and walk-forward. sklearn Pipelines. Model registry with metadata (features, hash, metrics, data range). | Metrics report covers balanced accuracy, F1, confusion matrix and expectancy after fees. No model is promoted unless it beats the baseline out of sample. |
| **6. SMC engine** | `app/smc/`: swings confirmed only after N right-side bars, HH/HL/LH/LL, BOS/CHoCH, FVG, order blocks, equal highs/lows, liquidity sweeps, premium/discount zones. Each event records timestamp, level, direction, validity, strength and timeframe. | Non-repainting test: events computed on `df[:t]` never change when later bars are added. |
| **7. Signal + risk** | `app/signals/` combines ML, technical, SMC and higher-timeframe confirmation into a typed `Signal`. `app/risk/` adds ATR stops, fee- and slippage-aware sizing, daily loss limit (3%), max drawdown (10%), exposure, consecutive-loss stop and cooldown. | Property tests: no trade without a valid stop, size within limits. |
| **8. Backtester** | Event-driven, bar-by-bar engine. Fills at the next bar open, intrabar SL/TP with a worst-case rule, fees and slippage. Walk-forward retraining. Metrics plus a buy-and-hold benchmark. | Deterministic tests on synthetic series with known answers. Reports label in-sample vs out-of-sample explicitly. |
| **9. Paper trading** | Engine that reuses the backtester's execution model on live closed candles and persists to the database. Restart-safe. A hard `LIVE_TRADING_ENABLED=false` guard with no order client. | Restart test. Fee and SL/TP tests. |
| **10. Database** | PostgreSQL with SQLAlchemy 2 and Alembic for candles, features, model versions, predictions, signals, orders, positions, trades, snapshots, backtests, logs and settings. | Migrations apply cleanly in Docker. Repository tests. |
| **11. FastAPI** | REST endpoints for every area in the spec, plus WebSocket streams for market and portfolio data. Pydantic validation, `/health`. | API tests with httpx/TestClient. |
| **12. Dashboard** | React, TypeScript, Vite, Tailwind, shadcn/ui and Lightweight Charts. Sections A–J from the spec, with explicit loading, empty, disconnected and error states. | Uses real API data only. Typecheck and build pass. |
| **13. Testing** | Unit, integration and API suites, plus coverage reporting. | CI-ready `make test`. |
| **14. Docker** | `docker compose` for api, worker, postgres and web, with health checks. | `docker compose up` brings up a healthy stack. |
| **15. Docs** | `ARCHITECTURE.md`, `README`, runbooks, design decisions. | |

**Target layout:**

```
backend/app/{config,data,features,smc,ml,signals,risk,backtest,paper,db,api,core}
backend/tests/   frontend/   legacy/   docker-compose.yml
```

### Honest expectations

The current model has **no demonstrated out-of-sample edge**. Phases 5 and 8 may show that the ML signal does not beat fees. That is a valid result, and the platform will report it rather than hide it. Real-money trading stays disabled, and nothing in the codebase will hold exchange keys with trade or withdraw permissions.
