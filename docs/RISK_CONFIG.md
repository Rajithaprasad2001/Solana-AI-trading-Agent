# Risk configuration (`app.risk.config.RiskConfig`)

All values are **research defaults**. They are hand-set, and none was optimised on historical or test-period profitability. Ratios are fractions (`0.01` = 1%) and are stored as `Decimal`. Floats are converted through their shortest `repr`.

Every decision records the config id (`RiskConfig().id`, a 12-character sha256 of `to_dict()`). Print the full config with `python -m app.risk config`.

## Capital limits

| Field | Default | Meaning |
|---|---|---|
| `risk_per_trade_pct` | 0.01 | Money lost if the stop is hit, **including** fees and slippage, as a share of equity. Values above 5% are refused. Must be ≤ the daily loss limit and ≤ `max_total_open_risk_pct`. |
| `max_daily_loss_pct` | 0.03 | Loss from the UTC day's starting equity (unrealized included) that halts trading until the next UTC midnight. |
| `max_drawdown_pct` | 0.10 | Fall from peak equity that halts trading until an operator resumes it. |

## Portfolio limits

| Field | Default | Meaning |
|---|---|---|
| `max_open_positions` | 3 | Open positions allowed at once. |
| `max_total_open_risk_pct` | 0.03 | Total open risk (from entry) including the new trade. The new trade's budget is cut to fit. |
| `max_symbol_exposure_pct` | 1.0 | Notional in one symbol ÷ equity. |
| `max_gross_exposure_pct` | 1.0 | Total notional ÷ equity. Values above 1 (leverage) are refused. |

## Loss streak and cooldown

| Field | Default | Meaning |
|---|---|---|
| `max_consecutive_losses` | 3 | A losing streak of this length blocks new trades for `loss_streak_cooldown_ms`. |
| `loss_streak_cooldown_ms` | 24 h | Pause after the streak limit. Each further loss restarts it, and a win resets the streak. |
| `cooldown_after_loss_ms` | 1 h | Pause after any losing trade (one 1h candle). |

## Costs

The fee and entry slippage are the same as the Phase 5 `CostModel`.

| Field | Default | Meaning |
|---|---|---|
| `fee_rate` | 0.001 | Fee per side, on the fill notional. |
| `slippage_rate` | 0.0005 | Adverse entry fill. |
| `stop_slippage_rate` | 0.001 | Adverse stop fill. A stop is a market exit into a moving market, so it is assumed to slip twice as much as entry. |
| `target_slippage_rate` | 0.0005 | Adverse target fill: a target is not assumed to fill at its price. |

## Stop loss

| Field | Default | Meaning |
|---|---|---|
| `stop_method` | `signal` | `signal`, `atr`, `swing`, `structure` or `order_block` (see RISK.md §4). Every method except `signal` and `atr` needs an SMC view. |
| `atr_stop_multiple` | 2.0 | Distance of the ATR stop. |
| `structure_buffer_atr` | 0.2 | Buffer beyond a structural level. |
| `min_stop_pct` / `max_stop_pct` | 0.002 / 0.08 | Allowed stop distance as a share of entry. |
| `min_stop_atr` / `max_stop_atr` | 0.25 / 4.0 | Allowed stop distance in ATR (when an ATR is known). |

## Take profit

| Field | Default | Meaning |
|---|---|---|
| `take_profit_mode` | `signal` | `signal` uses the structural target. `rr` uses the price for `rr_target` net R:R. |
| `rr_target` | 2.0 | Net R:R target when the mode is `rr`. |
| `rr_research_set` | 1.5, 2, 3 | The research ladder, reported for every decision. |
| `partial_take_profits` | off | For example `(("1.5", "0.5"), ("3", "0.5"))`: (net R:R, fraction) pairs. Fractions must sum to 1, and R:R values must increase. |
| `min_net_rr` | 1.5 | Minimum net R:R after all costs (blended across levels for partials). |

## Market data and signal freshness

| Field | Default | Meaning |
|---|---|---|
| `max_price_age_ms` | 65 min | The market price must be this fresh. The newest data the platform has is the last closed 1h candle, plus 5 minutes. An older price **halts** trading (`invalid_market_data`). |
| `max_entry_deviation_pct` | 0.01 | The market price must be within 1% of the signal's entry reference. |

## Bookkeeping

| Field | Default | Meaning |
|---|---|---|
| `recent_decisions` | 200 | Size of the decision log used for the rejection-reason counts. |

## Instrument spec (`InstrumentSpec`, default SOL/USDT)

| Field | Default | Note |
|---|---|---|
| `tick_size` | 0.01 | Price step. Stops round away from entry; R:R targets away from entry; signal targets toward entry. |
| `step_size` | 0.001 | Quantity step (quantities always round down). |
| `min_qty` / `max_qty` | 0.001 / 9,000,000 | |
| `min_notional` | 5 USDT | |
| `allow_short` | true | Paper research only. Assumes a margin or perpetual venue; borrow and funding costs are not modelled. |

These are Binance spot filter values used as research defaults. Re-check them against the public `exchangeInfo` before relying on them.

## Validation

`RiskConfig(...)` raises `RiskInputError("invalid_config")` in any of these cases:
- a ratio is out of range or the risk per trade exceeds 5%;
- the risk per trade exceeds the daily loss or open-risk limit;
- leverage is requested;
- a cost is ≥ 5%;
- the stop limits are inconsistent;
- the method or mode is unknown;
- partial take-profit fractions do not sum to 1.
