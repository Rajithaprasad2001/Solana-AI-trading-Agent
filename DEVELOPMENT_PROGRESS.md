# Development Progress

Phase plan: see PROJECT_AUDIT.md §8. Each phase is reported before the next starts.

| Phase | Status | Commit |
|---|---|---|
| 0. Safety net (git, Docker, pinned deps) | ✅ Done | see log |
| 1. Audit | ✅ Done | baseline |
| 2. Critical fixes (C1, C2, C5, C7 + C8) | ✅ Done | see log |
| 3. Centralized market data service | ✅ Done | see log |
| 4. Centralized feature engineering | ✅ Done | see log |
| 5. ML engine | ✅ Done — verdict: **no proven edge** | see log |
| 6. SMC engine | ⏳ Next (awaiting approval) | |
| 7–15 | Not started | |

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

## Phase 4 — 2026-12-07

`app/features/` — single indicator implementation, versioned JSON schema `sol_ta@1.0.0#3eaf836965d6`
(47 scale-free features: 31 base 1h + 8 context each for 4h and 1d), leak-free multi-timeframe
alignment, `FeatureService` on top of the market data service. Docs: `docs/FEATURES.md`.

- `live_feed.create_features` now delegates to `app.features.legacy` (same 27 legacy features for
  the existing model, built from the central indicators; ~430 lines of duplicated math removed).
- `features/indicators.py` (yfinance training script) moved to `legacy/features/`.
- 1d history extended to 1,200 days (2 requests) so 1d context warm-up does not cut the 1h dataset.
- Bugs found by the new tests: schema builder aliased module defaults (mutations leaked between
  calls); test helper produced a wrong-length array for n=0. Both fixed.

Real data (1h, 2024-12-07 → 2026-12-07): 17,520 rows, 16,515 fully valid, 1,005 invalid — all
warm-up (no gaps). First fully valid row 2025-01-18 15:00 UTC. Build time 0.09 s.

Verification: 152 offline tests pass (63 new feature tests) + 5 network tests; look-ahead tests
killed 4/4 injected leaks (mutation check); legacy adapter identical to old code (rtol 1e-13) and
live `main.py` output unchanged (MACD signal 0.347939, confidence 55.20%); multi-timeframe
alignment validated on all real rows (only closed, latest closed, closes match 1h rebuild) and a
200-row point-in-time replay matched exactly. Benchmarks: 500k 5m candles 0.46 s; 500k 1h full
frame 0.54 s (187 MiB); live window 43 ms.

Not done (by design): no model trained; `ai/sol_model.joblib` unchanged.

## Phase 5 — 2026-12-08

`app/ml/` (see ARCHITECTURE.md §2c, decisions D15–D23):
- cost-aware labels;
- chronological purged splits;
- LogReg / Random Forest / XGBoost, compared against always-HOLD, majority-class and buy & hold baselines;
- trading evaluation after fees and slippage;
- walk-forward retraining;
- a versioned model registry.

The protocol (`docs/ML.md`) was written before the real-data run, and its sha256 is stored in the results.
Run it with `python -m app.ml run`; it takes about 5 minutes.
It writes `docs/reports/phase5_ml_evaluation.md` and `phase5_ml_results.json`.

**Verdict: no proven edge.** No model passed the pre-registered validation/CV rule, so no
model is selected and always-HOLD (no trading) is preferred. The small positive test returns
come from only 7–63 trades. Every available bootstrap CI includes zero; LogReg has too few trades for a CI.

Data (Binance public; the cache was extended for this phase):

| TF | Candles | First (UTC) | Last closed (UTC) | Missing |
|---|---|---|---|---|
| 1h | 35,039 | 2022-12-08 18:00 | 2026-12-07 17:00 | 1 (2023-03-24 13:00, exchange outage) |
| 4h | 8,760 | 2022-12-08 16:00 | 2026-12-07 12:00 | 0 |
| 1d | 1,720 | 2022-03-23 | 2026-12-06 | 0 |

**Dataset**
- 33,100 decisions, 2023-01-19 15:00 → 2026-12-07 11:00 UTC.
- 1,927 rows dropped for feature warm-up or the gap restart, and 12 for undefined labels.
- Labels use a 6 × 1h horizon. Costs are a 0.10% fee plus 0.05% slippage per side, about 0.30% round trip.
- Label mix: SELL 41.2%, HOLD 17.2%, BUY 41.6%.

**Splits** (6 rows purged at each boundary):

| Split | Rows | Range (UTC) |
|---|---|---|
| Train | 19,854 | 2023-01-19 15:00 → 2025-06-03 13:00 |
| Validation | 6,614 | 2025-06-03 20:00 → 2026-03-06 09:00 |
| Test (evaluated once) | 6,620 | 2026-03-06 16:00 → 2026-12-07 11:00 |

Development (train + validation, 26,474 rows) holds the 5 forward purged CV folds.

**Validation and CV** (these were the selection inputs; buy & hold over validation was −46.48%):

| Model | Chosen params | Threshold | Val trades | Val net | CV mean net | CV folds > 0 | Eligible |
|---|---|---|---|---|---|---|---|
| LogReg | C 0.01, balanced | 0.50 | 35 | −7.49% | +17.21% | 3/5 | no (val < 0) |
| Random Forest | depth 6, leaf 50, balanced_subsample | 0.45 | 33 | +1.54% | −6.76% | 2/5 | no |
| XGBoost | depth 3, lr 0.03, balanced | 0.50 | 45 | −15.88% | −19.02% | 2/5 | no |

**Test** (after fees and slippage; long and short allowed, exit at the 6h horizon, no stops):

| Strategy | Trades | Net | Max DD | 95% CI expectancy per trade |
|---|---|---|---|---|
| Always-HOLD | 0 | 0.00% | 0.00% | – |
| Majority class (always long, re-entered every 6h) | 1,104 | −97.40% | −97.63% | [−0.41%, −0.23%] |
| LogReg @ 0.50 | 7 | +3.54% | −6.98% | n/a (fewer than 10 trades) |
| Random Forest @ 0.45 | 12 | +3.57% | −16.09% | [−2.33%, +2.53%] |
| XGBoost @ 0.50 | 63 | +0.60% | −18.12% | [−0.51%, +0.61%] |
| Buy & hold | 1 | −29.03% | −56.67% | – |

On the test set, balanced accuracy was 0.364–0.371 against 0.333 for both baselines, and ROC-AUC (OvR) was 0.537–0.561.

**Walk-forward** (36 windows, expanding window, retrained every 30 days). Equity growth by period:

| Model | Before validation (2024-01-19 → 2025-06-03) | Validation period | Test period (clean) |
|---|---|---|---|
| LogReg | +66.57% | −5.49% | +4.84% (8 trades) |
| Random Forest | +55.89% | −15.71% | −0.12% (16 trades) |
| XGBoost | +105.77% | −14.13% | −1.84% (70 trades) |
| Buy & hold (close-to-close) | +72.91% | −46.50% | −26.23% |

All of the walk-forward profit comes from 2024 to mid-2025. Those windows used settings chosen on later data, and the profit did not persist.

**Feature importance** (descriptive, not causal)
- Volatility features dominate across RF impurity, XGB gain and permutation importance:
  - `atr_pct_14`, `volatility_168`, `volatility_24`
  - `4h__atr_pct_14`, `hl_range_pct`, `bb_width_pct_20`
- The models lean on the volatility regime more than on direction, and overall skill on the test set is weak:
  - HOLD precision is about 0.25 against a 0.23 base rate.
  - BUY precision is 0.44–0.51 against 0.38.
  - SELL precision is 0.40–0.45 against 0.39.

**Class imbalance**
- HOLD is the minority class at about 17%.
- Validation balanced accuracy chose class weighting for all three models: +0.04 over unweighted models, which almost never predict HOLD.
- Validation log loss is worse with weights.

**Registry**
- Three candidates, all with status `candidate`; none is deployed:
  - `logreg-v1-20261207T183843Z`
  - `random_forest-v1-20261207T183933Z`
  - `xgboost-v1-20261207T184008Z`
- `metadata.json` and `index.json` are committed. `model.joblib` is git-ignored; regenerate it with `python -m app.ml run`.

**Verification**
- Tests: 203 offline tests pass (51 in `tests/ml`, including the slow end-to-end experiment tests), plus 5 network tests.
- Synthetic controls:
  - On a random walk, no model is eligible.
  - Planted momentum is detected.
  - Perturbing every test-period candle changes no selection output.
- Real run:
  - The dataset fingerprint is rebuilt identically.
  - Reloading from the registry (hash and schema checked) reproduces the stored test metrics exactly.
  - Refitting is deterministic (max |Δp| ≤ 1.7e-16).
  - A full re-run with the committed code reproduced every reported number.
- `ai/sol_model.joblib` is unchanged (blob 29198fb…).

**Changes made after seeing the results** (reporting only, no numbers changed):
- Added the walk-forward period breakdown and the counts of profitable, losing and no-trade windows.
- Made the caveat wording more precise.
- `phase5_ml_results.json` records these under `post_run_additions`.
- The registered models' `code.app_sources_sha256` reflects the code at training time, before these additions. The re-run above shows that the committed code reproduces the same numbers (0 differences).

**Fix made before the run:** `app/ml/trading.py` now reuses `indicators.pct_return`. The guard test requires one return implementation.

**Protocol note:** `docs/ML.md` does not state the threshold tie-break (on equal validation return, the lower threshold wins). No tie occurred in this run.

**Not done (by design)**
- No model is connected to `main.py`, the strategy or paper trading.
- Nothing is deployed.
- The legacy model is kept until a replacement is explicitly approved.
