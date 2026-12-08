# Phase 8 — Risk engine results

| | |
|---|---|
| Engine | `risk@1.0.0` |
| Default `RiskConfig` | id `ae39d5f2fc03` |
| Raw numbers | `phase8_risk_results.json` |

> **Research defaults, paper trading only.** The limits are hand-set (1% / 3% / 10% from the Phase 8 brief) and were not tuned on any outcome. This report shows how the engine sizes and filters. It does **not** measure profitability: no fills or trade outcomes were simulated.

## 1. Position sizing examples (`python -m app.risk size`)

All examples use equity 10,000 USDT and 1% risk, so the budget is 100 USDT. Costs are a 0.1% fee per side, 0.05% entry slippage and 0.1% stop slippage.

| Case | Quantity (SOL) | Notional | Price risk | Entry costs | Exit costs at stop | Max expected loss | Limited by |
|---|---|---|---|---|---|---|---|
| BUY 150, stop 146.50 (2.3%) | 24.888 | 3,735.07 | 87.11 | 5.60 | 7.29 | **99.998** | risk |
| SELL 150, stop 153.20 (2.1%) | 26.799 | 4,017.84 | 85.76 | 6.03 | 8.22 | **99.9999** | risk |
| BUY 150, stop 149.40 (0.4%), notional cap 10,000 | 66.566 | 9,989.89 | 39.94 | 14.98 | 19.88 | 74.80 | max notional |
| BUY 150, stop 120, equity 250 | 0.082 | 12.31 | 2.46 | 0.02 | 0.02 | 2.498 | risk |
| BUY 150, no stop | — | — | — | — | — | — | rejected: `missing_stop_loss` |

**Costs.** Costs are part of the risk. With a 2.3% stop they are about 13% of the loss at the stop. With a 0.4% stop they are 47% of it.

**Identity.** Every result satisfies: max expected loss = price risk + entry costs + exit costs ≤ budget. This holds exactly in Decimal.

**Property test.** 3,000 random cases were checked:
- the budget is never exceeded;
- the quantity is always a multiple of the step;
- one more step would always exceed the budget.

## 2. Stops and targets

**ATR stop.** BUY 150 with ATR 2.1 × 2 gives a stop at 145.80.

**Structural stops** were tested on constructed SMC views:

| Method | Result |
|---|---|
| Swing | the latest confirmed swing below entry − 0.2 ATR |
| Structure | the lowest swing of the leg that broke structure |
| Order block | the lower edge of the latest valid order block |

Invalidated order blocks and already-breached levels are rejected with `invalid_structure_level`.

**Net R:R targets** are fees and slippage included, and rounded away from entry. Example: SELL 150, stop 153.20:

| Net target | Price | Gross R:R | Net R:R | Expected exit fill |
|---|---|---|---|---|
| 1:1.5 | 143.96 | 1.89 | 1.5005 | 144.032 |
| 1:2 | 142.09 | 2.47 | 2.0024 | 142.161 |
| 1:3 | 138.37 | 3.63 | 3.0008 | 138.439 |

Reaching a net 1:2 needs a gross move of about 1:2.5, because costs and slippage take the difference.

## 3. Phase 7 signals through the risk engine

Run: `python -m app.risk signals` on the pinned Phase 5 snapshot, ending 2026-12-07T18:00Z.
- Each signal was evaluated against a flat paper account of 10,000 USDT, so positions never overlap here.
- The market price was the signal's entry reference, at the signal's close time.

| | ML veto (2026-03 → 2026-12) | ML off (2022-12 → 2026-12) |
|---|---|---|
| BUY/SELL signals | 36 | 233 |
| Approved | 32 | 224 |
| Rejected | 4: `risk_reward_below_minimum` 4 | 9: `risk_reward_below_minimum` 6, `stop_too_wide` 3 |
| Median quantity / notional | 82.2 SOL / 6,991 USDT | 50.2 SOL / 5,293 USDT |
| Median max expected loss | 99.999 USDT | 99.999 USDT |
| Median net R:R (risk engine) | 2.01 | 2.28 |
| Size capped by notional (100% of equity) | 6 | 26 |
| Time per evaluation | 0.31 ms | 0.35 ms |

**Why the risk engine rejects some signals the signal engine passed.** The two engines are independent, and the risk engine is stricter on purpose:
- it assumes 0.1% stop slippage instead of 0.05%;
- it rounds the stop away from entry and the structural target toward entry;
- it limits stops to 8% of entry.

Net R:R just above 1.5 in the signal engine can therefore fall below 1.5 here.

**Why notionals are large.** The median signal stop is about 1.1–1.25 ATR, roughly 1–1.5% of price. A 1% risk on such a stop needs 50–70% of equity in notional. Without leverage, the gross exposure limit of 100% caps 11–19% of positions; those then risk less than 1%.

## 4. Kill switch and account limits (tests)

| Scenario | Result |
|---|---|
| Default state | DISABLED: every signal is rejected with `kill_switch_disabled`, and the plan is still shown |
| `enable(mode="live")`, or loading a live-mode state | `LiveTradingForbidden` |
| Daily loss 3.1% | HALTED (`daily_loss_limit_reached`); released automatically at the next UTC midnight; the next day's approval works |
| Drawdown 10.08% from peak | HALTED; not released after 30 days; after a manual `resume` the next evaluation halts again while still in breach |
| 3 losses in a row | `consecutive_loss_limit` for 24 h (a cooldown, not a halt); approvals resume after it; a win resets the streak |
| Any loss | `cooldown_after_loss` for 1 h |
| NaN / 0 / negative / future / stale price | `invalid_market_data` and HALTED |
| Inconsistent portfolio (duplicate id, unknown symbol, missing mark, price beyond an open stop, cost > balance, time going backwards, non-portfolio account) | `portfolio_inconsistent` and HALTED |
| Unexpected exception inside the engine | `risk_calculation_failed` and HALTED (fail closed) |
| Manual `kill` | HALTED; `disable` does not clear it; only `resume` (operator + reason) does |
| Persistence | atomic JSON save/load round-trips; a missing file loads as DISABLED |

## 5. Benchmark (`scripts/bench_risk.py`, single process, Docker on the dev machine)

| Operation | Time |
|---|---|
| `size_position` (Decimal, costs, rounding) | 6.9 µs (≈144k/s) |
| `evaluate`, flat account, approved | 145 µs (≈6.9k/s) |
| `evaluate`, 2 open positions, approved | 164 µs (≈6.1k/s) |
| `evaluate`, kill switch DISABLED (rejected, plan computed) | 152 µs |
| `risk_report` (dashboard JSON) | 56 µs |

Risk evaluation is negligible next to signal generation, which takes about 5 ms per candle.
