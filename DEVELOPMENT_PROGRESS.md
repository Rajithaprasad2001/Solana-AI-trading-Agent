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
| 6. SMC engine | ✅ Done — analysis only, non-repainting verified; no edge claimed | see log |
| 7. Data snapshots + signal engine | ✅ Done — analysis only, non-repainting verified; no edge claimed | see log |
| 8. Risk management engine | ✅ Done — research defaults, paper only; no profitability claimed | see log |
| 9. Event-driven backtesting + paper trading | ✅ Done — pre-registered test: **no evidence of an edge**; paper only | see log |
| 10. PostgreSQL + FastAPI backend foundation | ✅ Done — opt-in DB, read-only API; Phase 9 results unchanged | branch `feature/phase10-backend` |
| 11. (next) | ⏳ Awaiting review of Phase 10 | |
| 11–15 | Not started | |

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

## Phase 6 — 2026-12-08

`app/smc/` is a deterministic Smart Money Concepts engine that does not repaint
(see ARCHITECTURE.md §2d and decisions D24–D33). Documentation:
- `docs/SMC_RULES.md`: the exact rules S/B/F/O/L/P/M/C, confirmation delays and lifecycles.
- `docs/SMC.md`: overview, outputs and usage.
- `docs/reports/phase6_smc_results.md` (`.json`): the results.

**What it does: analysis only.**
- **Swings:** HH/HL/LH/LL labels.
- **Structure:** BOS/CHoCH.
- **FVGs:** partial and full mitigation are tracked separately.
- **Order blocks:** created only at a BOS/CHoCH, from the last opposite candle of the leg, with an ATR displacement filter and a transparent strength score.
- **Liquidity:** BSL/SSL levels and EQH/EQL pools. A sweep (wick through, close back inside) is kept separate from a breakout (close beyond).
- **Premium/discount:** built from the confirmed dealing range.
- **Multi-timeframe:** 5m, 15m, 1h, 4h and 1d, using closed higher-timeframe candles only.
- **Confluence report:** 7 factors, each with its reasons and evidence. It has `analysis_only` set and creates 0 orders.
- **Chart objects.**
- **Access:** `SMCService` and the CLI `python -m app.smc {report,stats,mtf,chart,verify}`.

It reuses `app.data.validation`, `app.features.indicators` (ATR, volume ratio),
`app.features.warmup` and `align_context`. It contains no indicator math of its own,
and the guard test passes.

**Data**
- 5m and 15m were backfilled from Binance public data: 365 days, 105,120 and 35,040 candles, 0 gaps.
- 1h, 4h and 1d were deliberately not refreshed, so that the Phase 5 run stays reproducible (D33).

**Real data, default config.** Full results are in the report.

| TF | Candles | Swings | BOS / CHoCH | FVG | OB | EQH+EQL | Sweeps | Analyze |
|---|---|---|---|---|---|---|---|---|
| 5m | 105,120 | 13,129 | 2,449 / 2,541 | 19,754 | 4,012 | 938 | 4,343 | 1.16 s |
| 15m | 35,040 | 4,469 | 804 / 857 | 5,614 | 1,299 | 317 | 1,546 | 0.36 s |
| 1h | 35,039 | 4,343 | 865 / 783 | 4,983 | 1,284 | 283 | 1,469 | 0.34 s |
| 4h | 8,760 | 1,114 | 223 / 204 | 1,283 | 320 | 69 | 356 | 0.09 s |
| 1d | 1,720 | 198 | 30 / 42 | 273 | 58 | 10 | 73 | 0.02 s |

**Multi-timeframe (descriptive)**
- Timeframes 3–4× apart agree on the trend 65–68% of the time.
- Timeframes 12× or more apart agree 49–53% of the time, about what independent trends would give.
- 66–69% of BOS events point in the adjacent higher timeframe's trend direction, and 61–64% of CHoCH events point against it.
- None of these figures is a measure of predictive value.

**Non-repainting checks**
- Synthetic data:
  - Replay at **every** cut on random walks with gaps, in 3 configurations, and on all 10 hand-built scenarios.
  - Future perturbation at 60 random cuts plus the last one, in each of 3 configurations.
  - Result: 0 mismatches. The full serialised view was compared each time: objects, statuses, transitions, %, trend, zone and tentative swings.
- Real data: replay and perturbation at 51 cuts on each of the 5 timeframes. **0 mismatches.** The 1h series includes the 2023 gap.
- The harness detects repainting. Both injected leaks were caught: pivots confirmed on their own candle, and an ATR shifted one candle into the future.
- Multi-timeframe:
  - Higher-timeframe views use only candles closed by t.
  - Changing the still-open higher-timeframe candle changes nothing.
  - `alignment_frame` (`align_context`) agrees with `view_at` (object filtering).
  - A missing higher-timeframe candle gives "unknown", never a stale value.

**Tests**
- 318 offline tests pass, 115 of them new in `tests/smc`:
  - scenario tests for every pattern and its mirror;
  - replay and leak checks;
  - multi-timeframe, confluence, chart, service and config tests;
  - a regression test on real 1h data from 2025 Q1 against a golden file.
- 7 network tests pass, 2 of them new: a live report and a live replay.

**Benchmarks** (single process)
- About 70k candles/s; 500k 5m candles take 7.2 s.
- A live snapshot from the last 500 1h candles takes 6 ms.
- `as_of` takes 0.8 ms, and a confluence report 1.5 ms.
- Alignment frames take 13 ms for 1h+4h+1d and 46 ms for 5m with 4 higher timeframes.

**Fixed during the phase**
- The chart marker for a sell-side sweep had `upper < lower`. Fixed.
- Five hand-derived test expectations were wrong, and in each case the engine was correct:
  - a price at the range high is `premium`, not `above_range`;
  - wick mode also breaks at row 6;
  - a small FVG from rows 0–1 is still valid;
  - row 10 is a CHoCH with its own order block;
  - the invalidated order block's mitigation reaches 100% at row 10.
- Each one was re-derived by hand before the test was changed.

**Known limitations** (see `docs/SMC.md` §10)
- No rule has been evaluated for profitability.
- Detection is delayed by confirmation: swings appear 5 candles late, and an order block is known only when its break closes.
- Results depend on where the analysed window starts.
- Several simplifications: fixed-width pivots, liquidity from swings only, no breaker blocks.

**Not done (by design)**
- Nothing in `app/smc` is imported by `main.py`, the strategy, the risk manager or `app/ml`.
- No orders and no signals are produced.
- The ML models and the legacy `ai/sol_model.joblib` (sha256 `6590e3f8…`, matches the baseline) are untouched.

## Phase 7 — 2026-12-08

Phase 7 has two parts:
- **reproducible data snapshots** (`--end`);
- a centralized **signal engine** (`app/signals`), for analysis only.

Docs: `docs/DATA_SNAPSHOTS.md`, `docs/SIGNALS.md`, `docs/SIGNAL_RULES.md`. Results: `docs/reports/phase7_signals_results.md/.json`.

**Part A: data snapshots** (`app/data/snapshot.py`, `app/ml/runner.py`)
- **Boundary.** `--end` is a close-time bound: a candle is included iff `start[tf] ≤ open` and `open + tf ≤ end`. Each timeframe's start is pinned.
- **Time input.** Explicit UTC only: naive, date-only and non-UTC inputs are rejected.
- **Fingerprints.** One sha256 per timeframe plus a snapshot fingerprint. Manifests live in `data/snapshots/`.
- **Refusals.** A snapshot is refused if its end is in the future or the cache does not reach the end.
- **`SnapshotMarketData`.** It verifies the fingerprints, serves only snapshot candles, freezes the clock at `end`, and is read-only.
- **`app.ml run`.** Every run is pinned and writes a new folder under `models/registry/experiments/`. `--publish` refuses to overwrite, and `--no-register` is available. The command no longer writes `docs/reports/phase5_*`.
- **`app.ml reproduce`.** It checks the dataset fingerprint, re-runs the experiment, and deep-compares every number with the stored results.
- **Phase 5 pinned.** `data/snapshots/phase5_ml.json` (end 2026-12-07T18:00Z):
  - the dataset fingerprint equals the recorded one;
  - a full reproduction gave **0 differences** (exact comparison).
- **Cache update.** After pinning, the 1h/4h/1d cache was updated (+11 / +3 / +1 candles, 0 revised). The snapshot still verifies.
- **D33 is resolved.**

**Parts B–F: signal engine** (`app/signals`, engine `signals@1.0.0`)
- **Inputs.** Each decision at the close of a 1h candle combines:
  - SMC on 1h, 4h and 1d (Phase 6);
  - the `sol_ta` features, read as values only;
  - the ML candidate's probabilities;
  - volatility;
  - structure-based stop, target and net R:R, from the Phase 5 `CostModel`.
- **Gates.** G1 data checks come first; a failure gives no signal at all. Then G2–G8 run for each direction, then G9 duplicates. The result is BUY, SELL or HOLD with every required field, evidence, invalidation conditions and per-gate reason codes.
- **No averaging.** ML confidence is separate from the SMC confluence points, and scores are never averaged. Confidence counts the strong evidence families (`calibrated: false`).
- **ML defaults.**
  - Mode is `veto`, with a scale-free lean.
  - The default model is the candidate with the best *validation* balanced accuracy.
  - Candles inside the training period are `unavailable`.
  - Probabilities are rounded to 12 decimals, so a decision does not depend on batch size.
- **Change made after looking at data.** The first draft (absolute P ≥ 0.40, `confirm` mode) produced no signals at all. It was changed to the lean and `veto`, based on probability distributions and counts only, never on returns (SIGNAL_RULES.md G4).
- **Duplicates.** A duplicate is the same direction and setup that passed within the last 168 candles. This is a pure function of a window, so `latest` equals the full history exactly.
- **Phase 8 contract.** Phase 7 adds `SignalValidator` (V1–V8), the `RiskValidator` protocol, `RiskDecision`, and `PaperOrderIntent.from_approval`. `from_approval` refuses anything not risk-approved for that exact signal and content hash. Phase 7 has no risk implementation and no executor, and `Signal.executable` is always `False`.

**Results on the Phase 5 snapshot** (descriptive; outcomes deliberately not computed)
- **ML veto,** out-of-sample period 2026-03-06 → 2026-12-07, 6,626 candles:
  - 19 BUY and 17 SELL, about 3.6 a month;
  - 0 unavailable;
  - median net R:R 1.95.
- **ML off,** 2022-12 → 2026-12, 35,039 candles:
  - 107 BUY and 126 SELL, about 4.8 a month;
  - 502 unavailable (feature warm-up and the 2023 gap).
- **Gate funnel.** About 1% of candles pass every gate. The HTF gate and the net R:R gate remove the most.
- **Non-repainting on real data.** Replay and future perturbation compared 3,608 decisions per mode (veto and off): **0 mismatches**.
- **Live.** `latest --refresh` returned HOLD at 2026-12-08 05:00Z, with all failed gates listed.

**Benchmarks**

| Step | Time |
|---|---|
| Context for 35k candles | 0.7–0.9 s |
| One evaluation | 4 ms |
| Latest decision | about 1 s |
| History | 150–180 decisions/s in the 2k-candle benchmark; about 290/s for the full 4-year run |

**Tests**
- **387 offline tests pass**, 69 of them new. They run in about 3 minutes.
  - `tests/signals` (55):
    - bullish, bearish and mirrored setups;
    - ML/SMC conflicts in every mode;
    - insufficient confidence;
    - missing or invalid market data, features, HTF data and ML;
    - in-sample ML;
    - invalid stop, missing target, target inside costs, and R:R below the minimum;
    - conflicting directions and duplicates;
    - validator V1–V8: expired, drifted, tampered, future-dated and duplicate signals;
    - the risk-contract guards;
    - replay, perturbation and leak detection;
    - `latest` equal to the full history;
    - the snapshot service;
    - a real-data regression against the golden file for 2025 Q1, 2,160 decisions.
  - `tests/data_service/test_snapshot.py` (10): boundaries, UTC parsing, fingerprints, tamper detection, read-only behaviour.
  - `tests/ml/test_reproducibility.py` (4, marked slow): identical runs from one snapshot after the cache grows, and no overwrites.
- **9 network tests pass**, 2 of them new: a live latest decision and a live replay.
- The guard test still passes: no indicator math exists outside `app/features/indicators.py`.

**Fixed during the phase**
- No signals came out under the absolute ML threshold. Fixed by the lean and `veto` (see above).
- Real-data replay showed mismatches caused by last-bit `predict_proba` differences. Fixed by rounding the probabilities.
- Two test expectations were wrong; the engine was correct in both:
  - one opposing HTF trend correctly lowers confidence;
  - a stop-widening test depended on the random walk, so it now uses a deterministic `min_stop_atr`.

**Known limitations** (see `docs/SIGNALS.md` §7)
- No edge is claimed. Thresholds are hand-set.
- ML history covers only 9 months (training data runs up to 2026-03-06).
- Stops and targets come from 1h levels only.
- Entry is a reference close, not a fill.
- There is no risk engine yet.
- History runs at about 150–300 decisions/s.

**Not done (by design)**
- No orders, no exchange calls and no model deployment.
- Nothing in `app/signals` is imported by `main.py`, the strategy or the legacy risk manager.
- `ai/sol_model.joblib` (sha256 `6590e3f8…`), the registered models, the Phase 5 reports and `docs/ML.md` (protocol hash `98167a66…`) are unchanged.

## Phase 8 — 2026-12-08

`app/risk` is an independent, institution-style risk engine for paper trading only. It sits between the signal engine and the paper broker (Phase 9). Docs: `docs/RISK.md` and `docs/RISK_CONFIG.md`. Results: `docs/reports/phase8_risk_results.md` and `.json`.

**Components**
- `money.py`: Decimal money math (floats converted via their `repr`; NaN, inf and bool rejected).
- `config.py`: `RiskConfig` with the research defaults 1% risk per trade, 3% daily loss and 10% drawdown (validated, hashed id), plus `InstrumentSpec` (SOL/USDT tick 0.01, step 0.001, min notional 5).
- `sizing.py`:
  - the risk budget includes fees on both legs plus entry and stop slippage;
  - quantities are floored to the step;
  - the output gives notional, entry and exit costs, and max expected loss;
  - no size is ever computed without a valid stop.
- `stops.py`:
  - ATR, swing, structure and order-block stops; invalidated or breached structural levels are rejected;
  - stops are rounded away from entry;
  - limits are 0.2–8% of entry and 0.25–4 ATR;
  - `tighten_stop` refuses any widening.
- `targets.py`:
  - net R:R targets (1:1.5, 1:2, 1:3) with fees and entry, stop and target slippage;
  - a target is not assumed to fill at its price;
  - optional partial take-profits.
- `portfolio.py`: positions, equity, available balance, exposure, open risk, consistency checks.
- `monitors.py`: drawdown from peak, UTC daily loss, consecutive losses, cooldowns (1 h after a loss, 24 h after 3 losses in a row).
- `killswitch.py`:
  - DISABLED by default, no live mode;
  - HALTED on breaches or a manual kill, with manual resume;
  - a daily-loss halt releases at the next UTC midnight;
  - every change is logged; atomic JSON persistence.
- `engine.py`:
  - `RiskEngine` implements the Phase 7 `RiskValidator` protocol with checks R1–R9 and explicit reason codes;
  - each new trade's budget is cut to the remaining open-risk, daily-loss and drawdown room, with exposure caps;
  - fail closed: inconsistent portfolios, invalid market data and calculation errors halt trading.
- `analytics.py`: `risk_report` dashboard JSON.
- `__main__.py`: CLI `config`, `size`, `signals`.

**Phase 7 contract change (backward compatible)**
- `RiskDecision` gained optional `stop_loss`, `take_profit` and `plan` fields.
- `PaperOrderIntent.from_approval` uses the risk engine's levels and re-checks their sides.
- The Phase 7 tests still pass unchanged.

**Results** (descriptive; no outcomes simulated)

| | ML veto | ML off |
|---|---|---|
| Phase 7 signals on the Phase 5 snapshot | 36 | 233 |
| Approved | 32 | 224 |
| Rejected | 4 (all `risk_reward_below_minimum`) | 9 (6 R:R, 3 `stop_too_wide`) |

- **Why some are rejected:** the risk engine assumes stop slippage of 0.1% (the signal engine assumes 0.05%) and rounds conservatively.
- **Sizing:** every approved trade loses at most 1% of equity at its stop, costs included (median 99.999 of 100 USDT).
- **Notional cap:** the 100% gross exposure cap bound 6 of 32 and 26 of 224 trades.

**Benchmarks**

| Operation | Time |
|---|---|
| `size_position` | 6.9 µs |
| Full `evaluate` | 145–165 µs (about 6–7k/s) |
| `risk_report` | 56 µs |

**Tests**
- **510 offline tests pass**, 123 of them new in `tests/risk`. They cover:
  - position sizing: hand-checked examples for both sides, the cost identity, equality with the Phase 5 `CostModel`, step rounding, notional and maximum-quantity caps, instrument minimums;
  - a 3,000-case property test: the budget is never exceeded, and the budget is used fully;
  - invalid and missing stops, invalid account balances, and floating-point precision;
  - every stop method and validation code, and the no-widening rule;
  - net R:R targets rounding and their floors, target fills, target validation, partial take-profits;
  - fees and slippage;
  - maximum positions, conflicting positions, open-risk room and limit, exposure and balance caps, multiple open positions;
  - daily-loss halt and automatic release, daily-loss room, drawdown halt and manual resume, consecutive losses and cooldowns;
  - every kill switch state and transition, no live mode, persistence;
  - inconsistent portfolios, invalid or stale market data, fail-closed behaviour on exceptions;
  - paper intent only from an approval, using the risk engine's levels;
  - a real signal from the signal engine, analytics JSON, config validation;
  - independence: no signal-rule, exchange or order code in `app/risk`.
- **9 network tests pass.**

**Fixed during the phase**
- A BUY stop above entry was reported as `stop_already_breached` instead of `invalid_stop_loss`. The side check is now done against the signal's entry reference, before the market-breach check.
- Two test expectations were wrong; the engine was correct in both:
  - a drawdown from 11,000 to 10,300 is 6.36%, not 5%;
  - one engine instance correctly refuses time going backwards, so the reason-code test now uses a fresh engine per case.

**Known limitations** (see `docs/RISK.md` §11)
- The defaults have not been validated against returns. That is the backtest's job, under a pre-registered protocol.
- There is no model for a gap through the stop.
- The instrument spec is static.
- Short selling assumes a margin or perpetual venue, with no borrow or funding costs.
- The day's starting equity is the first value observed in the UTC day.
- Monitor state is process-local; it will be persisted in Phase 9.

**Not done (by design)**
- No orders, no exchange calls and no real-money path.
- No model changes: `ai/sol_model.joblib` (sha256 `6590e3f8…`), the registered models, the Phase 5 results and `docs/ML.md` (hash `98167a66…`) are unchanged.
- `main.py` and the legacy `strategy/risk_manager.py` are unchanged and are not connected.

## Phase 9 — 2026-12-08

**Event-driven backtester** (`app/backtest/`) and **paper trader** (`app/paper/`) sharing one simulation core. Simulation only: neither package imports ccxt or contains order code (tested).

| Area | Result |
|---|---|
| Events | 15 types; chronological log that refuses time going backwards |
| Execution | rules E1–E11 (`docs/EXECUTION_MODEL.md`): next-candle fills, adverse slippage, gap fills at the open, stop first when stop and target share a candle, targets need a trade-through, liquidity cap, limit orders |
| Accounts | separate `SpotAccount` (default, long only) and `FuturesAccount` (isolated margin, leverage 2, adverse funding, liquidation) |
| Risk | every signal goes through the Phase 8 `RiskEngine` with the full portfolio, then `PaperOrderIntent.from_approval` |
| Strategies | hold, buy-and-hold, EMA cross, ML-only, SMC-only, ML+SMC; no recomputed indicators |
| Protocol | `docs/BACKTEST_PROTOCOL.md`; locked sha256 `4b8c9381…` before the test period was run |
| Look-ahead | synthetic "different future" test + real-data truncation check at 3 cuts: identical events and equity; deterministic replay |
| Paper | SQLite, one transaction per candle, `order_id` primary key, writer lock; restart, crash and equivalence tests; kill switch DISABLED at start |

**Pre-registered results (test period 2026-03-06 → 2026-12-07, spot)**

| Strategy | Trades | Net return | Max drawdown | Verdict |
|---|---|---|---|---|
| ML + SMC (primary) | 15 | −1.13% | 4.66% | insufficient trades |
| Buy and hold | 1 | −29.27% | 56.67% | – |

The primary hypothesis is **not supported**: there are too few trades, and the 95% interval of mean R is [−0.66, +0.64]. No strategy in any period met the pre-registered evidence rule. Full results: `docs/reports/phase9_backtest_results.md`.

**Problems found during development (dev periods only, before the lock)**
- **Futures halt.** A futures account was halted as `portfolio_inconsistent`: funding had drained the wallet below the open position's notional. Fixed with a margin-based risk view (D54).
- **Drawdown freeze.** Sizing to the remaining drawdown room can freeze an account just above the 10% limit. This is correct Phase 8 behaviour; it is now reported (`position_below_minimum:drawdown_room`, `first_rejection`). The `no_account_halts` diagnostic variant was added to the protocol before the lock.
- **Event key clash.** Event data could clash with the `kind`/`ts` arguments. Fixed: the arguments are positional-only, and data `kind` is renamed `order_kind`.
- **Indicator rule.** `metrics.py` used `pct_change`. Replaced with the project's single `pct_return` (Phase 4 rule).

**Tests**
- 54 new tests.
- Full offline suite: 564 pass.
- Other phases' outputs are unchanged: `ai/sol_model.joblib`, the Phase 5/7/8 reports, the registered models and the risk engine behaviour. `RiskState.from_dict` is new and additive.

## Phase 10 — 2026-12-08

**PostgreSQL persistence and a read-only FastAPI backend.** Both are opt-in. SQLite stays the default paper store, and the simulation core has no database import (tested). Details: `docs/PHASE10_IMPLEMENTATION.md`, `docs/DATABASE.md`, `docs/API.md`.

| Area | Result |
|---|---|
| Database | `app/db/`: SQLAlchemy 2.1, Alembic `0001` (12 tables), psycopg 3. Money is NUMERIC (exact Decimal), time is TIMESTAMPTZ UTC. Natural keys are unique and duplicates are refused, never overwritten. |
| Paper | `PostgresPaperStore` (`--store postgres`): one transaction per candle, `FOR UPDATE` stale-writer check, advisory lock per account |
| Importers | Parquet candles (35,060 × 1h, 8,765 × 4h, 1,721 × 1d) and the 38 Phase 9 runs. A re-import is a no-op; a conflicting candle aborts the import. |
| Backtest runs | `run_id` is a UUID per execution; protocol hash and dataset / result fingerprints are separate, non-unique columns |
| API | 12 GET endpoints under `/api/v1`, READ ONLY transactions, pagination, filters, validation, safe errors, request ids, CORS from the environment, OpenAPI |
| Docker | `db` (no published port, health check, `pgdata` volume, password required) and `api` (127.0.0.1:8000, waits for a healthy db). `dev` is unchanged. |

**Conflicts resolved**
- Stop-loss, take-profit and liquidation fills have no order.
- Fill ids did not exist.
- Order ids repeat across accounts.
- Backtest fingerprints cannot identify a run.
- The monitor used raw SQL.

All are resolved without changing simulation behaviour (D60–D65).

**Verification**
- The Phase 9 plan was re-run: **38/38 identical fingerprints**.
- SQLite = PostgreSQL = backtester (spot and futures, with restarts).
- The model hash, reports and protocol are unchanged.
- Test counts are in the final report.

