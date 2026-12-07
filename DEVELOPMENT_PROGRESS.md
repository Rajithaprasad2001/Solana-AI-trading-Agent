# Development Progress

Phase plan: see PROJECT_AUDIT.md §8. Each phase is reported before the next starts.

| Phase | Status | Commit |
|---|---|---|
| 0. Safety net (git, Docker, pinned deps) | ✅ Done | see log |
| 1. Audit | ✅ Done | baseline |
| 2. Critical fixes (C1, C2, C5, C7 + C8) | ✅ Done | see log |
| 3. Centralized market data service | ✅ Done | see log |
| 4. Centralized feature engineering | ⏳ Next | |
| 3–15 | Not started | |

## Phase 0 — 2026-12-07

- `git init`, baseline commit of the untouched prototype (27 files).
- Dev environment: `python:3.12-slim` image `solana-agent-dev:py312` (867 MB).
  Code is bind-mounted; run everything through `docker compose run --rm dev ...`.
- Dependencies: direct pins in `requirements.txt`, full transitive pins in `constraints.txt`.
- Decisions:
  - `scikit-learn==1.9.1` pinned to match the existing pickled model.
  - `xgboost-cpu` instead of `xgboost` (saves ~200 MB of CUDA libraries).
  - `yfinance` intentionally **not** installed: `data/collector.py` is superseded by the
    Binance data service in Phase 3 (train and live must share one source — audit C3).
  - Node.js deferred to Phase 12 (Docker-based).
- Verified in container: Python 3.12.16, model loads, Binance public OHLCV reachable,
  `LIVE_TRADING_ENABLED=false`.

## Phase 2 — 2026-12-07

Fixed in place (no large refactor yet). New shared modules:

| File | Purpose |
|---|---|
| `features/schema.py` | lowercase column normalization, model-schema selection, no zero-fill |
| `ai/labels.py` | single label map: 1=BUY, 0=HOLD, -1=SELL; unknown -> HOLD |
| `ai/splits.py` | purged chronological split (drops last `TARGET_HORIZON`=6 train rows) |

| Bug | Fix | Regression tests |
|---|---|---|
| C1 feature-name case | `predictor`, `model.py` normalize columns; missing features raise | `tests/test_c1_feature_names.py` (incl. real model + real live file, offline end-to-end) |
| C2 inverted mapping | `predictor.class_to_signal` -> `ai.labels.label_to_signal` | `tests/test_c2_signal_mapping.py` |
| C5 incomplete candle | `live_feed.drop_incomplete_candles`; `predictor.assert_candle_closed` | `tests/test_c5_incomplete_candle.py` |
| C7 label leakage | `train.py`, `model.py` use `purged_chronological_split` | `tests/test_c7_label_leakage.py` (incl. real `train.py` run) |
| C8 (found in Phase 2) `main.py` printed "Risk Check: PASSED" for rejected trades | early return when `approved` is false | `tests/test_c8_risk_rejection_display.py` |

Other changes: `predictor` now rejects NaN/inf input instead of filling 0;
`train.py`/`model.py` accept `MODEL_OUTPUT` / `TRAIN_DATA_FILE` env overrides.

Verification:
- `docker compose run --rm dev pytest` -> **44 passed**.
- Same tests against the baseline code -> 8 failed + 1 collection error (the C1/C2/C5/C7 cases), proving they catch the bugs.
- Live cycle on Binance public data (17:48 UTC): forming 17:00 candle dropped, prediction on closed 16:00 candle,
  BUY 56.87% -> rejected by risk manager (LOW_CONFIDENCE < 60%), no trade.
- `ai/sol_model.joblib` **not** replaced.

Honest model metrics after purge (yfinance data, out-of-sample 20%):
accuracy 37.86%, macro-F1 0.31. Always predicting HOLD scores 38.2% on the same test set,
so the current model shows **no edge**. Addressed in Phases 3–5 (C3 data source, scale-free features, baselines).

Still open from audit: C3 (data source/volume scale), C4 (in-sample backtest), C6 (GUI zero-fill), technical debt.

## Phase 3 — 2026-12-07

New package `app/` (see ARCHITECTURE.md): `app/config.py`, `app/core/logging.py`,
`app/data/{timeframes,exchange,validation,store,service,__main__}.py`.

- Binance via ccxt, public endpoints only; retries with backoff on network/rate-limit errors.
- Strict validation (OHLC, non-finite, non-positive, negative volume, off-grid, conflicting dups → error;
  identical dups deduped; forming candle dropped; gaps reported, never filled).
- Parquet cache `data/cache/binance/SOL_USDT/<tf>.parquet` (git-ignored, 636 KB total) with embedded metadata;
  incremental updates; atomic writes.
- `live_feed.get_market_data` now reads through the service (same output columns; `ccxt` no longer imported there).
- `data/collector.py` (yfinance) moved to `legacy/data/` — nothing imported it.
- Dependency added: `pyarrow==26.0.1`. Image 867 MB → 1.1 GB.
- Bug found by tests: in ccxt 4.5 `RateLimitExceeded` is not a `DDoSProtection` subclass; fixed.

Historical data (backfill 2026-12-07, 730 days):

| TF | Candles | First (UTC) | Last closed (UTC) | Missing | Requests |
|---|---|---|---|---|---|
| 1h | 17,520 | 2024-12-07 18:00 | 2026-12-07 17:00 | 0 | 18 |
| 4h | 4,380 | 2024-12-07 16:00 | 2026-12-07 12:00 | 0 | 5 |
| 1d | 730 | 2024-12-07 | 2026-12-06 | 0 | 1 |

5m / 15m: supported and network-tested; backfilled on demand only (disk).

Verification: 89 offline tests pass (+5 network tests pass with `-m network`); stored data
re-validated independently; 1h aggregated to 4h matches Binance 4h exactly on 4,379 bars;
incremental update = 1 request, 0 duplicate rows; `main.py` cycle runs end-to-end from the cache.

Not done (by design): no model trained, `ai/sol_model.joblib` unchanged. Training still uses the
legacy yfinance CSV until Phase 4/5 switches it to this service.
