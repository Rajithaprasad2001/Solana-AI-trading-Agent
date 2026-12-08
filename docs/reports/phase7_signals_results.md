# Phase 7 — Data snapshots and signal engine results

The run used engine `signals@1.0.0` and feature schema `sol_ta@1.0.0#3eaf836965d6`.

| Item | Value |
|---|---|
| Default config | id `42e2a0455fec` (ML `veto`) |
| ML-off config | id `d6b7b1c06a5a` |
| ML model | `random_forest-v1-20261207T183933Z` (research candidate) |
| Data snapshot | `data/snapshots/phase5_ml.json`, id `SOLUSDT-20261207T180000Z-00044c0789da` |
| Data end | 2026-12-07T18:00:00Z |

The raw numbers are in `phase7_signals_results.json`.

> **Descriptive statistics only.** No signal outcome (return, hit rate, P&L) was computed. Profitability belongs to the Phase 8 backtester under a pre-registered protocol. Nothing here measures or implies an edge.

## 1. Phase 5 reproducibility

| Check | Result |
|---|---|
| Rebuilt dataset fingerprint | `38bd3b83…a7a6e9`, equal to the fingerprint recorded in Phase 5 |
| Full re-run (`app.ml reproduce`, run `20261208T051721Z_reproduce`) | **reproduced, 0 differences** (exact comparison, `rel_tol = 0`) |
| Cache update after pinning | 1h +11, 4h +3, 1d +1 candles; 0 revised |
| Snapshot verification after the update | passes; the dataset fingerprint is unchanged |
| Unpinned dataset after the update | different fingerprint (`8d6af6ed…`) |

The comparison ignored only these keys: `run_id`, `runtime_seconds`, `post_run_additions`, `data_snapshot`, `reproduction`, `models.*.registry`.

The Phase 5 report files, the registered models and `ai/sol_model.joblib` were not modified.

## 2. Decision history on the snapshot

Each 1h candle gets one decision, as known at its close.

| | ML veto (default) | ML off |
|---|---|---|
| Period (decision times, UTC) | 2026-03-06 17:00 → 2026-12-07 18:00 (out-of-sample for the model) | 2022-12-08 19:00 → 2026-12-07 18:00 |
| Decisions | 6,626 | 35,039 |
| Unavailable (no signal) | 0 | 502 (`features_unavailable` 502; overlapping `atr_unavailable` 82, `htf_data_missing` 1) |
| BUY / SELL | 19 / 17 | 107 / 126 |
| Signals per month (mean) | 3.6 (1 month without any) | 4.8 |
| Suppressed duplicates | 75 | 563 |
| Confidence medium / high | 26 / 10 | 161 / 72 |
| Median net R:R (after costs) | 1.95 | 2.31 |
| Median stop distance | 1.25 ATR | 1.13 ATR |
| Runtime | 34.8 s | 119.3 s |

**Gate funnel (veto, BUY).** Each figure is the % of evaluated candles where every gate up to that point passes:

| Gate | % passing |
|---|---|
| SMC bias | 32.7 |
| Trend | 32.5 |
| Trigger | 31.6 |
| Location | 23.7 |
| HTF | 9.0 |
| ML veto | 9.0 |
| Technical | 7.2 |
| Volatility | 7.2 |
| Stop | 4.8 |
| Target | 4.2 |
| Reward vs costs | 3.8 |
| Net R:R | 1.2 |
| Confidence | 0.9 |

SELL is similar: 0.8% of candles pass every gate. The HTF gate and the R:R gate remove the most candles.

**ML in veto mode.** It removed 0 of the BUY candidates and 0.9 percentage points of the SELL candidates. Most of the time the model leans neither way strongly enough to veto.

**ML threshold history.** The first draft required an absolute P(d) ≥ 0.40 in `confirm` mode, and with it **no** signal survived. The class-balanced candidates put about 40% of their probability on HOLD. Two changes followed:
- the gate moved to the scale-free lean;
- the default mode moved to `veto`.

These changes were based on probability distributions and signal counts only, never on returns. See `docs/SIGNAL_RULES.md` G4.

## 3. Non-repainting on real data

`python -m app.signals verify --snapshot data/snapshots/phase5_ml.json --bars 500 --cuts 12` checks the last 500 candles of the snapshot at 14 cuts. It compares the complete decision records, including the signal content hash.

| Mode | Check | Decisions compared | Mismatches |
|---|---|---|---|
| veto | replay | 3,608 | **0** |
| veto | future perturbation (all TFs, prices ×U(0.85, 1.15)) | 3,608 | **0** |
| off | replay | 3,608 | **0** |
| off | future perturbation | 3,608 | **0** |

An earlier run (200 bars, 8 cuts, 916 decisions) also gave 0 mismatches. That run came after probabilities were rounded to 12 decimals. Before the rounding, the RandomForest's `predict_proba` varied in the last bit with batch size, which caused spurious record differences.

The synthetic tests check four more things:
- replay and perturbation in both modes;
- that a deliberately leaky model **is** detected;
- that `latest` equals the last decision of the full history;
- that no input dated after `as_of` is used.

## 4. Benchmark (`scripts/bench_signals.py`, single process, Docker on the dev machine)

| Step | ML veto | ML off |
|---|---|---|
| Snapshot load + fingerprint verification (3 TFs) | 0.03 s | — |
| Context: SMC 1h/4h/1d + 47 features + ML, 35,039 candles | 0.90 s | 0.71 s |
| Inputs at one candle | 1.5 ms | 1.4 ms |
| One evaluation (all gates + signal record) | 4.0 ms | 3.8 ms |
| Latest decision (replays the 168-candle window) | 0.87 s | 1.08 s |
| History of 2,000 candles | 11.0 s (182/s) | 13.1 s (153/s) |

## 5. Live check

`python -m app.signals latest --refresh` returned **HOLD** at 2026-12-08T05:00Z. The failed gates were:
- `smc_confluence_insufficient`
- `smc_trend_mismatch`
- `htf_not_confirmed`
- `technical_confirmation_insufficient`
- `invalid_stop_loss`

No order was created or sent.
