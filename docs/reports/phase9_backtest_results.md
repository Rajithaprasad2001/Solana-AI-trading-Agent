# Phase 9 backtest results

**Simulation only.** No real orders were placed. These numbers are not a profitability claim.

| Item | Value |
|---|---|
| Protocol | `phase9-backtest-protocol@1`, sha256 `4b8c9381…2381e96`, locked 2026-12-08T14:35:11Z, before any test-period run (`docs/BACKTEST_PROTOCOL.md`) |
| Data | snapshot `SOLUSDT-20261207T180000Z-00044c0789da` (fingerprint `00044c07…`), SOL/USDT 1h, Binance public data |
| Periods | train 2023-01-19 → 2025-06-03 · validation 2025-06-03 → 2026-03-06 · **test 2026-03-06 → 2026-12-07** |
| Account | 10,000 USDT; Phase 8 risk config `ae39d5f2fc03`; spot config `ebf6fa2bc318`; futures config `dea8099b73b1` |
| ML model | `random_forest-v1-20261207T183933Z` (research candidate, threshold 0.45). Evaluated on the test period only, because earlier periods are in-sample for it. |
| Raw results | `phase9_backtest_results.json` (every run: metrics, trades with provenance, curves, stats) |
| Charts | `phase9_test_equity_spot.svg`, `phase9_test_equity_futures.svg` |

## 1. Verdict

**The primary hypothesis is not supported.** The pre-registered primary is `ml_smc`, spot, test period. It made 15 trades, below the 30-trade minimum. Its net return was −1.13%, and the 95% CI of its mean R is [−0.66, +0.64].

- No strategy in any period or variant meets the evidence rule: ≥ 30 trades, the whole 95% CI of mean R above 0, and a positive net return.
- No winner is selected. The protocol forbids choosing one on the test period.
- The only positive test-period result is `ml_only` at +0.08% over 9 trades. That is indistinguishable from zero.
- `smc_only` and `ml_smc` are **identical** in spot. The ML veto removed 2 of the 38 SMC signals, and neither of those two would have been traded. In the configured futures run they also match; in the diagnostic futures run the veto changed 2 trades, and the result was slightly worse.
- Buy-and-hold lost −29.27% in the test period (max drawdown 56.67%). The strategies lost less mainly because they were in the market only 5–10% of the time. That is not evidence of skill.

## 2. Results tables

`Verdict` applies the pre-registered rule. The configured runs use the locked Phase 8 risk config. In the "Diagnostic (no account halts)" runs, the daily-loss and drawdown halts are set to 0.99, which shows each strategy's behaviour without the account freezes. These diagnostic runs were defined before the lock and are **not** used for any decision.

### test / spot

| Strategy | Trades | Net | Gross | Win rate | PF | Mean R | 95% CI mean R | Max DD | Sharpe | Sortino | Calmar | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `hold` | 0 | +0.00% | +0.00% | – | – | – | – | 0.00% | – | – | – | `no_trades` |
| `buy_and_hold` | 1 | -29.27% | -29.02% | 0.0% | 0.00 | – | – | 56.67% | -0.48 | -0.68 | -0.65 | `insufficient_trades` |
| `ema_cross` | 17 | -6.37% | -3.56% | 17.6% | 0.48 | -0.40 | [-0.89, +0.16] | 10.00% | -1.40 | -1.91 | -0.83 | `insufficient_trades` |
| `ml_only` | 9 | +0.08% | +0.68% | 55.6% | 1.02 | 0.01 | [-0.56, +0.65] | 2.15% | 0.05 | 0.08 | 0.05 | `insufficient_trades` |
| `smc_only` | 15 | -1.13% | +1.73% | 33.3% | 0.89 | -0.08 | [-0.66, +0.64] | 4.66% | -0.24 | -0.35 | -0.32 | `insufficient_trades` |
| `ml_smc` | 15 | -1.13% | +1.73% | 33.3% | 0.89 | -0.08 | [-0.66, +0.64] | 4.66% | -0.24 | -0.35 | -0.32 | `insufficient_trades` |

### test / futures

| Strategy | Trades | Net | Gross | Win rate | PF | Mean R | 95% CI mean R | Max DD | Sharpe | Sortino | Calmar | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `ema_cross` | 22 | -6.35% | -2.93% | 27.3% | 0.53 | -0.10 | [-0.61, +0.44] | 10.02% | -1.49 | -1.89 | -0.83 | `insufficient_trades` |
| `ml_only` | 9 | +0.06% | +0.68% | 55.6% | 1.02 | 0.01 | [-0.56, +0.65] | 2.15% | 0.04 | 0.07 | 0.04 | `insufficient_trades` |
| `smc_only` | 28 | -9.34% | -2.95% | 21.4% | 0.53 | -0.40 | [-0.80, +0.07] | 10.01% | -1.66 | -2.12 | -1.21 | `insufficient_trades` |
| `ml_smc` | 28 | -9.34% | -2.95% | 21.4% | 0.53 | -0.40 | [-0.80, +0.07] | 10.01% | -1.66 | -2.12 | -1.21 | `insufficient_trades` |

### validation / spot

| Strategy | Trades | Net | Gross | Win rate | PF | Mean R | 95% CI mean R | Max DD | Sharpe | Sortino | Calmar | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `hold` | 0 | +0.00% | +0.00% | – | – | – | – | 0.00% | – | – | – | `no_trades` |
| `buy_and_hold` | 1 | -47.44% | -47.21% | 0.0% | 0.00 | – | – | 69.96% | -0.70 | -0.98 | -0.82 | `insufficient_trades` |
| `ema_cross` | 44 | -9.87% | -4.37% | 22.7% | 0.64 | -0.24 | [-0.58, +0.12] | 10.00% | -1.43 | -2.00 | -1.28 | `no_evidence_of_edge` |
| `smc_only` | 12 | -6.31% | -3.62% | 16.7% | 0.34 | -0.55 | [-1.00, +0.12] | 6.31% | -2.14 | -2.42 | -1.31 | `insufficient_trades` |

### validation / futures

| Strategy | Trades | Net | Gross | Win rate | PF | Mean R | 95% CI mean R | Max DD | Sharpe | Sortino | Calmar | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `ema_cross` | 69 | -3.99% | +5.68% | 33.3% | 0.90 | -0.05 | [-0.34, +0.25] | 10.02% | -0.37 | -0.51 | -0.52 | `no_evidence_of_edge` |
| `smc_only` | 14 | -7.86% | -4.69% | 14.3% | 0.29 | -0.62 | [-1.01, -0.04] | 10.00% | -2.12 | -2.41 | -1.03 | `insufficient_trades` |

### train / spot

| Strategy | Trades | Net | Gross | Win rate | PF | Mean R | 95% CI mean R | Max DD | Sharpe | Sortino | Calmar | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `hold` | 0 | +0.00% | +0.00% | – | – | – | – | 0.00% | – | – | – | `no_trades` |
| `buy_and_hold` | 1 | +663.74% | +665.03% | 100.0% | – | – | – | 66.06% | 1.40 | 2.27 | 2.05 | `insufficient_trades` |
| `ema_cross` | 144 | +16.95% | +34.41% | 36.1% | 1.20 | 0.13 | [-0.09, +0.36] | 10.00% | 0.70 | 1.14 | 0.68 | `no_evidence_of_edge` |
| `smc_only` | 23 | -9.94% | -6.10% | 17.4% | 0.44 | -0.45 | [-0.87, +0.08] | 10.00% | -1.12 | -1.45 | -0.43 | `insufficient_trades` |

### train / futures

| Strategy | Trades | Net | Gross | Win rate | PF | Mean R | 95% CI mean R | Max DD | Sharpe | Sortino | Calmar | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `ema_cross` | 33 | -8.19% | -4.63% | 21.2% | 0.62 | -0.28 | [-0.67, +0.14] | 10.01% | -0.76 | -1.03 | -0.35 | `no_evidence_of_edge` |
| `smc_only` | 20 | -10.00% | -6.18% | 15.0% | 0.35 | -0.57 | [-1.00, -0.08] | 10.00% | -1.37 | -1.64 | -0.43 | `insufficient_trades` |

### Diagnostic (no account halts): test / spot

| Strategy | Trades | Net | Gross | Win rate | PF | Mean R | 95% CI mean R | Max DD | Sharpe | Sortino | Calmar | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `ema_cross` | 58 | -11.24% | -1.57% | 24.1% | 0.70 | -0.20 | [-0.51, +0.13] | 14.68% | -1.35 | -1.97 | -0.99 | `no_evidence_of_edge` |
| `ml_only` | 9 | +0.08% | +0.68% | 55.6% | 1.02 | 0.01 | [-0.56, +0.65] | 2.15% | 0.05 | 0.08 | 0.05 | `insufficient_trades` |
| `smc_only` | 15 | -1.13% | +1.73% | 33.3% | 0.89 | -0.08 | [-0.66, +0.64] | 4.66% | -0.24 | -0.35 | -0.32 | `insufficient_trades` |
| `ml_smc` | 15 | -1.13% | +1.73% | 33.3% | 0.89 | -0.08 | [-0.66, +0.64] | 4.66% | -0.24 | -0.35 | -0.32 | `insufficient_trades` |

### Diagnostic (no account halts): test / futures

| Strategy | Trades | Net | Gross | Win rate | PF | Mean R | 95% CI mean R | Max DD | Sharpe | Sortino | Calmar | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `ema_cross` | 86 | -3.49% | +11.80% | 30.2% | 0.93 | -0.03 | [-0.31, +0.25] | 11.51% | -0.28 | -0.42 | -0.40 | `no_evidence_of_edge` |
| `ml_only` | 9 | +0.06% | +0.68% | 55.6% | 1.02 | 0.01 | [-0.56, +0.65] | 2.15% | 0.04 | 0.07 | 0.04 | `insufficient_trades` |
| `smc_only` | 30 | -9.36% | -2.67% | 23.3% | 0.56 | -0.35 | [-0.74, +0.11] | 10.72% | -1.57 | -2.02 | -1.14 | `no_evidence_of_edge` |
| `ml_smc` | 28 | -9.93% | -3.38% | 21.4% | 0.52 | -0.40 | [-0.80, +0.07] | 10.59% | -1.74 | -2.21 | -1.22 | `insufficient_trades` |

### Diagnostic (no account halts): validation / spot

| Strategy | Trades | Net | Gross | Win rate | PF | Mean R | 95% CI mean R | Max DD | Sharpe | Sortino | Calmar | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `ema_cross` | 57 | -10.98% | -3.79% | 24.6% | 0.69 | -0.20 | [-0.50, +0.12] | 13.23% | -1.41 | -2.02 | -1.08 | `no_evidence_of_edge` |
| `smc_only` | 12 | -6.31% | -3.62% | 16.7% | 0.34 | -0.55 | [-1.00, +0.12] | 6.31% | -2.14 | -2.42 | -1.31 | `insufficient_trades` |

### Diagnostic (no account halts): validation / futures

| Strategy | Trades | Net | Gross | Win rate | PF | Mean R | 95% CI mean R | Max DD | Sharpe | Sortino | Calmar | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `ema_cross` | 85 | -2.42% | +9.36% | 34.1% | 0.95 | -0.02 | [-0.28, +0.25] | 11.38% | -0.16 | -0.23 | -0.28 | `no_evidence_of_edge` |
| `smc_only` | 32 | -13.49% | -6.76% | 15.6% | 0.45 | -0.46 | [-0.86, +0.05] | 20.94% | -1.96 | -2.54 | -0.83 | `no_evidence_of_edge` |

### Diagnostic (no account halts): train / spot

| Strategy | Trades | Net | Gross | Win rate | PF | Mean R | 95% CI mean R | Max DD | Sharpe | Sortino | Calmar | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `ema_cross` | 172 | +3.53% | +24.67% | 33.7% | 1.03 | 0.03 | [-0.16, +0.24] | 20.68% | 0.19 | 0.29 | 0.07 | `no_evidence_of_edge` |
| `smc_only` | 67 | -14.77% | -4.24% | 23.9% | 0.68 | -0.23 | [-0.55, +0.11] | 14.95% | -0.84 | -1.22 | -0.44 | `no_evidence_of_edge` |

### Diagnostic (no account halts): train / futures

| Strategy | Trades | Net | Gross | Win rate | PF | Mean R | 95% CI mean R | Max DD | Sharpe | Sortino | Calmar | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `ema_cross` | 243 | -19.41% | +7.56% | 28.8% | 0.86 | -0.08 | [-0.24, +0.09] | 22.38% | -0.61 | -0.87 | -0.39 | `no_evidence_of_edge` |
| `smc_only` | 119 | -26.45% | -7.87% | 23.5% | 0.65 | -0.25 | [-0.50, +0.01] | 26.45% | -1.23 | -1.79 | -0.46 | `no_evidence_of_edge` |

## 3. Primary run detail (`ml_smc`, spot, test)

All 15 trades were longs.
- 10 stop-losses at exactly −1R.
- 5 take-profits at +1.51R to +2.01R.
- Win rate 33.3%. Expectancy −0.08R (−112.62 USDT).
- R quantiles (5/25/50/75/95%): −1.00, −1.00, −1.00, +1.56, +1.98.
- Costs: fees 172.33 USDT, slippage 113.61 USDT. Costs turn a gross +1.73% into a net −1.13%.
- Signals: 36 actionable. 17 SELLs were ignored (spot cannot short). 2 were blocked as duplicate positions. 16 were approved by the risk engine and 1 was rejected (`risk_reward_below_minimum`). 15 filled, and 1 was rejected at the fill (`insufficient_balance_at_fill`).
- Uncertainty:
  - block-bootstrap Sharpe CI [−2.70, +1.88];
  - CI of mean return per trade [−1.67%, +1.67%].

**Monthly returns: ml_smc vs buy-and-hold**

| Month | ml_smc | buy-and-hold |
|---|---|---|
| 2026-03 | −1.00% | −1.86% |
| 2026-04 | −0.99% | −0.13% |
| 2026-05 | +2.58% | −0.78% |
| 2026-06 | 0.00% | −10.64% |
| 2026-07 | −0.34% | −1.09% |
| 2026-08 | +0.99% | +41.43% |
| 2026-09 | +0.70% | +14.61% |
| 2026-10 | −2.97% | −19.12% |
| 2026-11 | 0.00% | −24.04% |
| 2026-12 (to 7th) | 0.00% | −17.38% |

**Drawdown**
- Max drawdown 4.66%, over 7 episodes.
- The account was under water 88% of the time.
- The worst episode started in October and had not recovered by the end of the data (1,632 h).

## 4. Execution statistics (test period, all runs)

| Item | Count |
|---|---|
| Candles with stop **and** target both touched (E9, stop assumed first) | 0 |
| Opens that gapped through a stop (E6) | 0 |
| Partial fills (1% volume cap) | 0 |
| Liquidations (futures) | 0 |
| Entry rejections at the fill | 1 (`insufficient_balance_at_fill`, smc_only / ml_smc spot) |

SOL/USDT 1h rarely gaps, and the 1% participation cap does not bind at 10,000 USDT. So in this data the conservative tie rules hardly changed any outcome. The tests cover them with synthetic candles.

Futures runs also paid adverse funding: 28.09 USDT for smc_only and ml_smc, 30.48 USDT for ema_cross.

## 5. Halts and freezes (the Phase 8 risk engine at work)

| Run | What happened |
|---|---|
| futures `ema_cross` (train, validation, test), futures `smc_only` (train, test), futures `ml_smc` (test) | The **max-drawdown halt** (10%) triggered. In a backtest no operator resumes it, so the account stays halted until the end (94 signals rejected afterwards in test `ema_cross`). |
| spot `ema_cross` (all periods), spot `smc_only` (train), futures `smc_only` (validation) | **Freeze** just above the drawdown floor. Every new position would be sized below the instrument minimum (`position_below_minimum:drawdown_room`: 43 rejections in test `ema_cross`). This is correct Phase 8 behaviour, reported here rather than hidden. |
| `ml_only` | 18 `consecutive_loss_limit` rejections; no halt |

These halts and freezes are why the diagnostic variant exists. It shows that removing them does not reveal an edge:
- test-period `ema_cross` makes 58 trades in spot (−11.24%) and 86 in futures (−3.49%);
- every CI includes 0.

## 6. Development-period observations

**These periods were used for development, not evaluation.**

- **Train.** `ema_cross` spot made +16.95% over 144 trades, CI [−0.09, +0.36]: no evidence of an edge. Buy-and-hold made +663.74% in the same bull market.
- **Validation.** `ema_cross` spot −9.87%; buy-and-hold −47.44%.
- **SMC.** `smc_only` lost money in every dev period and mode.

## 7. Integrity checks

- **Look-ahead check on real data** (`python -m app.backtest verify --cuts 3`). Run on `smc_only`, validation, spot. The signals were recomputed from data truncated at 2025-08-11, 2025-10-19 and 2025-12-27. Events (30, 83 and 99) and equity curves before each cut were **identical** to the full-data run. A deterministic replay gave the same fingerprint.
- **Reproducibility.** The whole plan, 22 configured and 16 diagnostic runs, was run twice with the final code. Fingerprints and metrics were identical.
- **Before the lock.** Bugs found while running the **development periods only** were fixed before the protocol was locked:
  - exit ordering across positions;
  - the futures margin view for the risk engine;
  - reporting of drawdown freezes.

  After the lock, no parameter was changed. No test-period result was used to change anything.

