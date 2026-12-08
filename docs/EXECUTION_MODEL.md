# Execution model (Phase 9)

The backtester and the paper trader fill simulated orders with the same rules (`app/backtest/execution.py`, `app/backtest/simulation.py`). Only each candle's open, high, low and close are known; the path inside the candle is not. Where the outcome depends on that path, every rule takes the outcome that is never better for the account than what could really have happened.

No rule sends anything to an exchange.

## 1. Order of events in one candle

| Time | What happens |
|---|---|
| Candle open `t` | Pending orders fill or are rejected. Futures funding is charged (00/08/16 UTC). Stops, targets and liquidations that the open gapped through are executed. |
| Inside the candle | Stops, targets and liquidations that the high/low touched are executed. Their events are stamped at the close, `intrabar = true`, because the exact time is unknown. Limit entries fill. |
| Candle close `t + 1h` | The candle is marked to market (equity, drawdown). The risk monitor updates its limits. Time exits are submitted. The signal decided at this close is processed: rules, then the risk engine, then the order is submitted. |

The event log refuses any event older than the previous one (`ChronologyError`). A signal must be stamped exactly at the close of the candle it is processed with. An order can never fill on the candle whose close created it.

## 2. Rules

| Rule | Situation | Fill / outcome |
|---|---|---|
| E1 | Order created at a candle's close | Fills no earlier than the **next** candle's open. Never at the signal candle's close. |
| E2 | Market entry | open × (1 + 0.05%) for a BUY, open × (1 − 0.05%) for a SELL; fee 0.10% of the fill notional |
| E3 | Entry checks at the fill | Rejected with a reason code if: the signal expired (`signal_expired_before_fill`); the open is beyond the stop (`stop_breached_before_fill`) or the target (`target_reached_before_fill`); the open is > 1% from the signal entry (`entry_price_deviation_at_fill`); the account cannot pay (`insufficient_balance_at_fill`); or, in futures, the stop lies beyond the liquidation price (`stop_beyond_liquidation`) |
| E4 | Liquidity | At most 1% of the **previous** candle's volume fills. The current candle's volume is not known at its open. The rest is cancelled (partial fill). Below the instrument minimum the order is rejected (`insufficient_liquidity`). |
| E5 | Limit entry (optional; the default is market) | Fills at the open if the open is at or through the limit. Otherwise it fills at the limit if the candle trades through it by one tick, with no slippage. A limit filled inside a candle can still be stopped in that candle (worst case), but cannot take profit there. Cancelled at signal expiry. |
| E6 | Open gaps through the stop | Fill at **open** × (1 − 0.10%) for a long. This is worse than the stop, and can lose more than 1R. |
| E7 | Low reaches the stop | Fill at stop × (1 − 0.10%) for a long |
| E8 | Target | Needs the high to trade **through** the target by ≥ 1 tick. Fills at target × (1 − 0.05%) for a long, even when the open gapped beyond the target: never at the better open. |
| E9 | Stop **and** target inside one candle (no gap) | The **stop** is assumed to come first. The count is reported as `ambiguous_stop_and_target`. |
| E10 | Futures liquidation | Long liquidation price = entry × (1 − 1/L) / (1 − mmr); short = entry × (1 + 1/L) / (1 + mmr). A gap through it loses the **whole isolated margin**. |
| E11 | Market exit (opposite signal, time exit) | Next open × (1 ∓ 0.05%). At the end of data it is the last close × (1 ∓ 0.05%). |

Shorts mirror every rule: a BUY to close pays more, and a stop fill is stop × (1 + 0.10%).

## 3. Costs

| Cost | Value | Note |
|---|---|---|
| Trading fee | 0.10% per fill | Limit fills too: no maker rebate is assumed |
| Entry slippage | 0.05% | Same as Phase 5 and Phase 8 |
| Stop slippage | 0.10% | A stop is a market order into a moving market |
| Target slippage | 0.05% | A target is not assumed to fill at its exact price |
| Market exit slippage | 0.05% | |
| Funding (futures) | 0.01% of the notional every 8 h | No historical funding data. Adverse by default: both sides pay. |

The costs equal the Phase 8 risk configuration. The simulator therefore never fills more favourably than the risk engine assumed when it sized the trade. When a stop fills as planned, the trade loses exactly −1.000R. The test `test_stop_inside_candle_fills_at_stop_with_stop_slippage` checks this.

Slippage is inside the fill price. It is reported separately as `slippage_cost = quantity × |fill − market price|`. Gross PnL = net PnL + fees + slippage + funding.

## 4. Account modes

| | Spot (default) | Futures (simulation only) |
|---|---|---|
| Positions | longs only | longs and shorts |
| A SELL signal | closes the open long at the next open; never opens a short | opens a short, or closes an open long |
| Balance | cash: BUY pays notional + fee | wallet: fees, realized PnL and funding |
| Equity | cash + Σ quantity × mark | wallet + unrealized PnL |
| Available (risk engine) | cash | wallet − margin used (`FuturesPortfolioState`) |
| Leverage | none | margin = notional / 2 (isolated). Position size is still capped at 1 × equity by the risk engine. |
| Liquidation | – | whole isolated margin lost |
| Code | `SpotAccount` | `FuturesAccount` (separate class; never mixed) |

## 5. Things the model cannot know

- **Path inside a candle.** Stop first when both levels are inside a candle. An intrabar limit fill cannot take profit in the same candle.
- **Queue position and market depth.** A fixed slippage plus the 1% participation cap stand in for them. On SOL/USDT 1h the cap almost never binds at a 10,000 USDT account size.
- **Real funding rates and borrow costs.** A constant adverse rate is charged.
- **Exchange outages, rejects and partial maker fills.** These are not modelled.
- **Stop detection in paper trading.** It happens on closed 1h candles, not ticks. The paper trader reaches the same decision as the backtest, but up to one hour later than a live stop order would.
