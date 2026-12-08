# Risk engine (Phase 8)

`app/risk/` is the independent risk validator that sits between the signal engine and paper trading. It sizes positions, checks stops and targets, and enforces the portfolio and account limits. It can halt all trading. Every field of `RiskConfig` is documented in [RISK_CONFIG.md](RISK_CONFIG.md). The results are in [reports/phase8_risk_results.md](reports/phase8_risk_results.md).

> **Paper trading only.**
> - Nothing in `app/risk` talks to an exchange.
> - The kill switch has no live mode and starts **DISABLED**.
> - `Settings` refuses `LIVE_TRADING_ENABLED=true`.
>
> **Research defaults.** The defaults (1% per trade, 3% daily loss, 10% drawdown, …) are hand-set research values from the Phase 8 brief. They are not optimised settings, and none was tuned on historical or test-period profitability.

## 1. Flow

```
Market data ─► Features ─► SMC ─► ML ─► Signal engine (Phase 7)
                                              │  Signal (analysis record, executable=False)
                                              ▼
                          SignalValidator V1–V8 (structure, expiry, drift)          app.signals.validation
                                              ▼
                          RiskEngine.evaluate(signal, account, now, market price)   app.risk (this phase)
                                              ▼  RiskDecision (approved + reason codes + plan)
                          PaperOrderIntent.from_approval(signal, decision)          paper only; Phase 9 executes
```

- A signal never bypasses risk validation. `PaperOrderIntent.from_approval` refuses anything without an approved `RiskDecision` bound to that exact signal (its id and content hash).
- The quantity, stop and target always come from the risk decision.
- `app/risk` imports no signal-engine rules, and a test enforces this. It reads a `Signal` as data only.

## 2. Modules

| Module | Purpose |
|---|---|
| `money.py` | Decimal conversion (floats via their shortest `repr`; NaN, inf and bool rejected), tick/step rounding |
| `config.py` | `RiskConfig` (validated, hashed `id`), `InstrumentSpec` (tick, step, min qty, min notional), `Costs` |
| `sizing.py` | net loss/gain per unit with fees and slippage; `size_position` |
| `stops.py` | ATR, swing, structure and order-block stops; `validate_stop`; `tighten_stop` (never widens) |
| `targets.py` | R:R targets net of costs (1:1.5, 1:2, 1:3); validation; partial take-profit plans |
| `portfolio.py` | `Position`, `PortfolioState`: equity, available balance, exposure, open risk, consistency checks |
| `monitors.py` | `RiskMonitor`: peak/drawdown, UTC daily loss, loss streak, cooldowns, equity history |
| `killswitch.py` | `KillSwitch`: ENABLED / DISABLED / HALTED, audit log, JSON persistence |
| `engine.py` | `RiskEngine`: checks R1–R9 → `RiskDecision`; implements `app.signals.interfaces.RiskValidator` |
| `analytics.py` | `risk_report`: dashboard JSON (`risk_report@1`) |
| `__main__.py` | CLI `python -m app.risk {config,size,signals}` |

## 3. Position sizing

The calculation is per unit of quantity. `s_in` is the entry slippage, `s_stop` the stop slippage and `f` the fee rate.

```
BUY   entry fill = entry·(1+s_in)     stop fill = stop·(1−s_stop)
      loss/unit  = entry_fill·(1+f) − stop_fill·(1−f)
SELL  entry fill = entry·(1−s_in)     stop fill = stop·(1+s_stop)
      loss/unit  = stop_fill·(1+f) − entry_fill·(1−f)

risk budget  = min(equity × risk %, open-risk room, daily-loss room, drawdown room)
quantity     = floor_to_step(risk budget / loss per unit), then capped by notional limits
max expected loss = quantity × loss/unit = price risk + entry costs + exit costs  ≤ risk budget
```

- **Never without a stop.** With no valid stop, sizing raises `missing_stop_loss` or `invalid_stop_loss`.
- **Rounding.** The quantity is rounded **down** to the step, so rounding never adds risk.
- **Notional caps** only lower the size. They come from the symbol exposure limit, the gross exposure limit and the available balance, with the entry fee included.
- **Instrument minimums.** A size below `min_qty` or `min_notional` is rejected (`position_below_minimum`). It is never rounded up.
- **Same costs as Phase 5.** With equal slippage on both legs, the per-unit result equals the Phase 5 `CostModel` net return (tested).
- **Rooms** are each measured against the account limits:

| Room | Calculation |
|---|---|
| open-risk room | `equity × max_total_open_risk_pct` − open risk of the existing positions (measured from entry) |
| daily-loss room | equity − daily floor − loss if every open position hit its stop now (measured from mark) |
| drawdown room | the same as the daily-loss room, against the drawdown floor |

## 4. Stops

| Method | BUY rule (SELL mirrors) |
|---|---|
| `signal` (default) | the signal's structural stop, validated independently |
| `atr` | entry − `atr_stop_multiple` × ATR |
| `swing` | latest confirmed swing low below entry − `structure_buffer_atr` × ATR |
| `structure` | the latest break must be bullish. The stop is the lowest confirmed swing low between the broken swing and the break (else the latest swing low before the break), − buffer |
| `order_block` | the most recent **still valid** bullish order block below entry: its lower edge (a close below it invalidates the block) − buffer |

**Validation codes**, checked in this order:

1. `missing_stop_loss`.
2. `invalid_stop_loss`: wrong side of the entry reference, or ≤ 0.
3. `stop_already_breached`: the market price is already beyond the stop.
4. `stop_too_tight` / `stop_too_wide`: outside 0.2–8% of entry, or outside 0.25–4 ATR.

Structural levels that were invalidated, expired or already breached are rejected with `invalid_structure_level`.

**Rounding.** A stop is rounded **away** from entry to the tick, and the size is computed from the rounded stop.

**No widening.** A stop is never moved farther away:
- `tighten_stop` raises `stop_widening_forbidden` for any move that adds risk;
- a stop that fails the limits is **rejected**, never adjusted to fit.

## 5. Take profit

**Net R:R** = net gain per unit at the target ÷ net loss per unit at the stop. It includes fees on both legs and entry, stop and target slippage.

**No exact fills.** A target is not assumed to fill at its exact price: the expected exit fill is worse by `target_slippage`. The Phase 9 paper broker must also require price to trade **through** a target, not just touch it.

**Target sources:**

| Source | How the price is set |
|---|---|
| `take_profit_mode = "signal"` (default) | the signal's structural target, rounded **toward** entry (it must be reachable) |
| `take_profit_mode = "rr"` | the price whose **net** R:R equals `rr_target`, solved exactly, then rounded **away** from entry (the stated R:R is a floor) |
| research ladder | 1:1.5, 1:2 and 1:3, computed for every decision (`plan.rr_research_ladder`) |

**Partial take-profits** (optional, `partial_take_profits`):
- Each level is a (net R:R, fraction) pair. Fractions must sum to 1.
- Quantities are floored to the step, and the last level takes the remainder.
- Every part must meet the instrument minimums.
- The blended net R:R must be ≥ `min_net_rr`.

**Rejection codes:** `invalid_take_profit` (wrong side, or does not cover costs) and `risk_reward_below_minimum`.

## 6. Portfolio and account limits

| Check | Code | Effect |
|---|---|---|
| open positions ≥ `max_open_positions` | `max_positions_reached` | reject |
| opposite position in the same symbol | `conflicting_position` | reject (no hedging) |
| open risk room ≤ 0 | `max_open_risk_reached` | reject (otherwise it caps the size) |
| symbol / gross exposure room ≤ 0 | `symbol_exposure_limit` / `gross_exposure_limit` | reject (otherwise it caps the size) |
| available balance ≤ 0 | `insufficient_balance` | reject (otherwise it caps the size) |
| daily loss ≥ 3% of the UTC day's starting equity | `daily_loss_limit_reached` | **halt** until the next UTC midnight |
| drawdown ≥ 10% from peak equity | `max_drawdown_reached` | **halt**, manual resume |
| consecutive losses ≥ 3 | `consecutive_loss_limit` | no new trades for 24 h (each further loss restarts it) |
| any losing trade | `cooldown_after_loss` | no new trades for 1 h |

**What counts.** Equity includes unrealized PnL, so open losers count toward the limits. Every check accounts for all open positions.

**Monitor input.** The account owner (Phase 9) feeds the monitor:
- `RiskEngine.on_equity(account, now)` at each valuation;
- `RiskEngine.on_trade_closed(pnl, ts)` when a position closes.

## 7. Kill switch

| State | Meaning |
|---|---|
| **DISABLED** | Default. Nothing is approved. `enable(by, reason, mode="paper")` turns paper trading on. `mode="live"` raises `LiveTradingForbidden`. |
| **ENABLED** | Paper approvals are possible; every other check still applies. |
| **HALTED** | Nothing is approved. Only `resume(by, reason)` re-enables trading, after review. `disable` does not clear a halt. |

**Automatic halts** (fail closed):
- daily loss limit;
- maximum drawdown;
- invalid market data (price not finite or ≤ 0, timestamp in the future, or older than `max_price_age_ms`);
- a risk calculation error (any unexpected exception);
- an inconsistent portfolio (duplicate ids, unknown symbol, missing mark, a price beyond an open stop, positions at cost exceeding the balance, time going backwards, balance or equity ≤ 0).

**Manual halt.** `kill(by, reason)` stops trading by hand.

**Release.** Only a halt whose every active reason is the daily loss limit is released automatically, at the next UTC midnight. Every change is logged with time, operator and reason. `save` / `load` persist the switch as JSON with an atomic write, and a missing file loads as DISABLED.

A missing market timestamp is rejected (`market_data_timestamp_missing`) but does not halt.

## 8. Decision record (`RiskDecision`)

| Field | Content |
|---|---|
| `approved` | true only if every check passes and the kill switch is ENABLED |
| `reasons` | `({"code", "detail"}, …)`; when blocked, the kill switch reason comes first |
| `quantity`, `risk_amount`, `stop_loss`, `take_profit` | set only when approved |
| `checks` | per check (account, market_data, signal, account_limits, portfolio, stop_loss, take_profit, budget, kill_switch): passed + issues |
| `plan` | exact decimal strings: stop details and ATR source; target; the 1:1.5/2/3 ladder; risk budget rooms; `size` (quantity, notional, entry/exit costs, max expected loss, binding limit); net and gross R:R; costs; config id; entry price |

The plan is filled even when the decision is rejected, as far as the checks allow, so a rejection can be inspected.

## 9. Analytics (`risk_report`)

`risk_report(engine, account, now)` returns JSON for the dashboard with these fields:
- account equity, available balance;
- current exposure (gross, net, per symbol);
- open risk (amount, % of equity, limit);
- risk per trade;
- daily PnL (total and realized);
- maximum and current drawdown;
- consecutive losses;
- risk status (kill switch state, halts, cooldown, trading allowed);
- rejection reasons (counts over the last 200 decisions);
- recent decisions, open positions, limits.

Exact decimal strings are under `exact`.

## 10. CLI

```bash
docker compose run --rm dev python -m app.risk config                               # research defaults + instrument spec
docker compose run --rm dev python -m app.risk size --entry 150 --stop 146.5 --equity 10000
docker compose run --rm dev python -m app.risk signals --ml-mode veto               # Phase 7 signals → risk (flat account)
docker compose run --rm dev python scripts/bench_risk.py
```

`signals` evaluates every historical BUY/SELL signal on the pinned Phase 5 snapshot. Each signal is evaluated against a fresh flat paper account, with the kill switch enabled in memory for the research run. It reports approvals, rejection codes and sizes. **No fills or outcomes are simulated.**

## 11. Known limitations

- **Defaults are not validated.** No parameter has been tested for its effect on returns, by design: the backtester comes next, under a pre-registered protocol.
- **Gaps through the stop.** The maximum expected loss assumes the stop fills within `stop_slippage_rate` (0.1%). A gap through the stop can lose more. There is no gap or liquidity model.
- **Instrument spec is static.** It holds research values for Binance spot SOL/USDT. It is not fetched from `exchangeInfo`.
- **Shorts.** Shorts assume a margin or perpetual venue. Borrow and funding costs are not modelled.
- **Day boundary.** The day's starting equity is the first equity observed in the UTC day, not a true 00:00 valuation.
- **One currency, no leverage.** The engine works in a single quote currency (USDT), with no leverage (`max_gross_exposure_pct ≤ 1`) and no cross-asset correlation.
- **Process-local state.** The monitor state lives in the process. The kill switch can be persisted; persisting the monitor is Phase 9 work.
