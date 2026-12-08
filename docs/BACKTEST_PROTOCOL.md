# Phase 9 backtest protocol (pre-registered)

This protocol was fixed before any test-period result was computed. The machine-readable version is `app/backtest/protocol.py`. `python -m app.backtest protocol --lock` writes it, with its sha256, to `docs/reports/phase9_backtest_protocol.json`. The runner refuses the test period unless the current protocol hashes to the locked value. Any later change needs a new protocol version, and that change must be disclosed.

Everything below is a hand-set research default. Nothing was tuned on a backtest result. The Phase 5 protocol and results, the Phase 7 reports, the registered models and `ai/sol_model.joblib` are not modified.

## 1. Data

| Item | Value |
|---|---|
| Snapshot | `data/snapshots/phase5_ml.json`, id `SOLUSDT-20261207T180000Z-00044c0789da` |
| Fingerprint | `00044c0789dae921…5f95a` (checked on load) |
| Instrument | SOL/USDT, Binance public klines |
| Timeframes | 1h base; 4h and 1d context (higher-timeframe candles are used only once closed) |
| Coverage | 2022-12-08 → 2026-12-07T18:00Z (one missing 1h candle) |

## 2. Periods

These are the Phase 5 blocks. A period contains the candles whose open time is ≥ start and whose close time is ≤ end. Each run starts flat with 10,000 USDT. Any position still open at the end is closed at the last close, with exit costs.

| Period | Start (UTC) | End (UTC) | Role |
|---|---|---|---|
| train | 2023-01-19 15:00 | 2025-06-03 20:00 | development (in-sample for the ML model) |
| validation | 2025-06-03 20:00 | 2026-03-06 16:00 | development (in-sample for the refit ML model) |
| test | 2026-03-06 16:00 | 2026-12-07 18:00 | **final out-of-sample, evaluated once** |

The registered model `random_forest-v1-20261207T183933Z` was chosen by the Phase 7 rule: highest validation balanced accuracy. Phase 5 refit it on train plus validation. For that reason the strategies that use ML run **only on the test period**.

## 3. Strategies

| Strategy | Rule | Signals through risk engine |
|---|---|---|
| `hold` | never trades | – |
| `buy_and_hold` | all cash into SOL at the first open (fee + slippage), sold at the last close | no (benchmark, no stop) |
| `ema_cross` | `ema_spread_20_50` (EMA20/EMA50 − 1) changes sign between consecutive closes; stop 2 ATR, target net 2R, valid 3 bars | yes |
| `ml_only` | model argmax is BUY/SELL with probability ≥ the model's own threshold (0.45), out-of-sample candles only; stop 2 ATR, target net 2R, exit after the 6-bar label horizon | yes |
| `smc_only` | Phase 7 signal engine, ML off (config `d6b7b1c06a5a`) | yes |
| `ml_smc` | Phase 7 signal engine, ML veto, the default (config `42e2a0455fec`) | yes |

ATR is the feature `atr_pct_14 × close`. EMA values come from the feature pipeline; nothing is recomputed.

### Run plan

| Period | Spot (primary) | Futures (secondary) |
|---|---|---|
| train | hold, buy_and_hold, ema_cross, smc_only | ema_cross, smc_only |
| validation | hold, buy_and_hold, ema_cross, smc_only | ema_cross, smc_only |
| test | all six | ema_cross, ml_only, smc_only, ml_smc |

In futures mode the buy-and-hold benchmark still uses spot accounting.

**Primary hypothesis.** The default configuration (`ml_smc`, spot) has a positive expected net R per trade on the test period.

**Diagnostic variant `no_account_halts`.** This is the same set of runs, but the daily-loss and drawdown limits are set to 99% (risk config `55002eb84bc8`). Under the real limits a strategy can be frozen by its own early losses; this variant lets every one of its signals be traded. It separates signal quality from account protection. It is reported separately and is never used for a verdict.

## 4. Costs, sizing, stops, targets

These are the Phase 8 risk configuration `ae39d5f2fc03`.

**Costs (every fill)**

| Cost | Value |
|---|---|
| Fee, every fill | 0.10% |
| Entry slippage | 0.05% |
| Market exit slippage | 0.05% |
| Stop slippage | 0.10% |
| Target slippage | 0.05% |

**Futures**

| Item | Value |
|---|---|
| Leverage | 2, isolated margin |
| Maintenance margin | 0.5% |
| Funding | 0.01% every 8 h at 00, 08 and 16 UTC |

Funding is charged adversely: every position pays, longs and shorts alike. No historical funding data is used. A liquidated position loses its whole margin.

**Sizing.** Risk is 1% of equity, including all costs. The budget is the smallest of:
- the per-trade risk;
- the open-risk room (3%);
- the daily-loss room (3%);
- the drawdown room (10%).

Notional is capped at the lowest of:
- equity (no leverage in sizing, futures included);
- symbol exposure;
- available balance (futures: free margin).

**Account limits**

| Limit | Value |
|---|---|
| Daily loss | 3%: halts until the next UTC midnight |
| Drawdown | 10%: halts. A backtest has no operator, so the halt lasts to the end of the run |
| Losing streak | 3 losses: 24 h cooldown |
| After any loss | 1 h cooldown |
| Open positions | max 3 |
| Per symbol | max 1 |

**Stops and targets**
- **Stops:** the signal's stop, rounded away from entry, between 0.2% and 8% and between 0.25 and 4 ATR; it is never widened.
- **Targets:** the signal's target, rounded toward entry, with a net R:R of at least 1.5. There are no partial take-profits.

## 5. Execution

The full rules are in `docs/EXECUTION_MODEL.md` (E1–E11). In short:
- **Next candle.** An order created at a close fills no earlier than the next open (market order).
- **Gaps.** A gap through the stop fills at the open, minus stop slippage.
- **Same candle.** When the stop and the target are both inside one candle, the stop is assumed to come first.
- **Targets.** A target fills only if the price trades through it by one tick. It fills at the target minus slippage, never at a better price.
- **Entry rejection.** An entry is rejected at the open if:
  - the open is beyond the stop or the target;
  - the open is more than 1% from the signal entry;
  - the signal has expired;
  - the account cannot pay for it.
- **Partial fills.** A fill is capped at 1% of the previous candle's volume.
- **Spot:** long only. A SELL signal closes the open long at the next open.
- **Futures:** an opposite signal closes the opposite position. It does not reverse the position on the same signal.

## 6. Metrics

- **Returns:** net and gross return. Gross return = net + fees + slippage + funding.
- **Trades:**
  - number of trades, winning and losing trades, win rate;
  - profit factor, average win and average loss;
  - expectancy, in money and in R;
  - average holding time, longest losing streak.
- **Ratios:** max drawdown; Sharpe, Sortino and Calmar, from daily equity annualised over 365 days.
- **Costs and breakdowns:** fees, slippage and funding; long/short split.
- **Series:** monthly returns, daily PnL, R distribution, drawdown episodes.
- **Uncertainty:**
  - a bootstrap 95% interval (10,000 resamples, fixed seed) of the mean R and of the mean return per trade;
  - a moving-block bootstrap (7-day blocks) of the Sharpe ratio.

## 7. Decision rule

| Verdict | Condition |
|---|---|
| `no_trades` / `insufficient_trades` | fewer than 30 trades: no claim of any kind |
| `positive_expectancy_evidence` | ≥ 30 trades, **and** the 95% bootstrap interval of the mean R lies entirely above 0, **and** the net return is > 0 |
| `no_evidence_of_edge` | everything else |

Even `positive_expectancy_evidence` covers a single period. It is not proof of a durable edge, and it does not enable any trading.

No strategy is selected on the test period. Every run is reported, and a failed primary hypothesis is reported as failed.
