# Backtesting (Phase 9)

`app/backtest/` replays closed candles through an event-driven simulation of the whole chain:

```
Binance data (pinned snapshot) → features → SMC → ML → signal engine → RISK ENGINE → execution → portfolio
```

The **same** `Simulation` core runs the paper trader (`docs/PAPER_TRADING.md`), so a backtest and a paper account fed the same candles and signals end in the same state (tested). Nothing in the package can reach an exchange: there is no ccxt import, and a test enforces it.

Related documents:
- `docs/EXECUTION_MODEL.md`: fill rules.
- `docs/BACKTEST_PROTOCOL.md`: the frozen evaluation protocol.
- `docs/reports/phase9_backtest_results.md`: the results.

## 1. Modules

| Module | Role |
|---|---|
| `config.py` | `BacktestConfig`: mode (spot default / futures), costs (default = Phase 8 risk config), execution options, futures margin and funding; validated, hashed (`id`) |
| `events.py` | 15 event types; `EventLog` is append-only and refuses time going backwards (`ChronologyError`) |
| `execution.py` | `Candle`, the fill rules E1–E11 as pure functions (`entry_block`, `exit_hits`, `limit_fill`, slippage) |
| `accounts.py` | `SpotAccount` and `FuturesAccount` (separate), `SimPosition`, `Fill`, `FuturesPortfolioState` (margin-based view for the risk engine), `check_books` |
| `simulation.py` | `Simulation.on_candle(candle, signal)`: the event-driven core; `Order`; persistence (`to_state` / `load_state`) |
| `strategies.py` | hold, buy-and-hold, EMA cross, ML-only (registered model), SMC-only and ML+SMC (Phase 7 engine) |
| `engine.py` | `run_backtest`: replay a period; `BacktestResult` with a deterministic `fingerprint()` |
| `metrics.py` | performance analytics with bootstrap uncertainty and the verdict rule |
| `protocol.py` | the frozen protocol, its hash and lock |
| `runner.py` | runs the protocol plan on the snapshot; real-data look-ahead check |
| `report.py` | results tables, compact JSON, SVG equity charts |

## 2. Event flow for one signal

```
candle close ─► SIGNAL ─► rules: opposite position? spot SELL? duplicate position? duplicate order id?
            ─► RiskEngine.evaluate (Phase 8, full portfolio view)  ─► RISK_DECISION (approved / reason codes)
            ─► PaperOrderIntent.from_approval (signal re-validated, bound to the decision by id + hash)
            ─► ORDER_SUBMITTED (pending; fill_not_before = this close)
next open   ─► ORDER_FILLED or ORDER_REJECTED (E3 checks)  ─► POSITION_UPDATE (opened)
later       ─► STOP_LOSS / TAKE_PROFIT / LIQUIDATION / time or opposite exit ─► POSITION_UPDATE (closed)
every close ─► CANDLE, PORTFOLIO_UPDATE (equity, balance, exposure, drawdown), risk monitor update
```

A signal never bypasses the risk engine. The only things that skip it are the duplicate and conflict rules, and they can only **block** a trade. With the kill switch DISABLED (the Phase 8 default) every signal is rejected with `kill_switch_disabled`.

Each order, position and trade keeps its provenance:
- strategy, signal id and content hash;
- signal engine version and config id;
- feature schema id;
- model id, version and status;
- risk validator and risk config id;
- backtest config id.

## 3. Look-ahead prevention

| Guard | How |
|---|---|
| Causal inputs | Features, SMC, ML and signals come from components that were verified non-repainting in Phases 4–7. Each decision uses only candles closed by its close. |
| Clock | Every event and candle must be ≥ the previous one (`ChronologyError`). |
| Signal timing | A signal is accepted only with the candle that closes at its `signal_ts`. |
| Next-candle fills | An order created at a close fills at a later open (E1). The liquidity cap uses the previous candle's volume. |
| Test: different futures | Two datasets equal up to a cut and different after it produce identical events and equity before the cut (`test_future_data_cannot_change_past_events`). |
| Real-data check | `python -m app.backtest verify` recomputes the signals from data truncated at 3 cut points. Events and equity before each cut are identical to the full-data run, and a replay gives the same fingerprint. |

## 4. Portfolio accounting

Money is `Decimal` in USDT.

- **Identities.** These are checked in the tests after every kind of fill:
  - spot cash = initial + realized PnL − positions at cost;
  - futures wallet = initial + realized PnL;
  - equity = initial + realized PnL + unrealized PnL.
- **Realized PnL** = price PnL − fees − funding.
- **Trade fields.** Each trade records gross PnL, fees, slippage, funding, net PnL, the planned risk, its R multiple, its return on notional, the bars held and the exit reasons.
- **Several positions.** Multiple simultaneous positions are supported. The risk engine sees all of them: open risk, exposure, and the cap on the number of positions. Duplicate positions per symbol are refused above `max_positions_per_symbol` (default 1). Opposite positions are closed by an opposite signal (`opposite_signal_action`).
- **Book checks.** `check_books` runs after every candle; any inconsistency raises immediately.

## 5. Metrics (`metrics.py`)

**Returns**
- initial and final balance;
- net return and gross return, before fees, slippage and funding.

**Trades**
- total, winning and losing trades;
- win rate, profit factor;
- average win and average loss;
- expectancy, in USDT and in R.

**Risk ratios**
- max drawdown;
- Sharpe and Sortino, from daily equity annualised over 365 days;
- Calmar = CAGR / max drawdown.

**Behaviour**
- average holding hours;
- longest losing streak;
- fees, slippage and funding totals;
- long and short split;
- time in market.

**Series**
- daily equity, daily PnL, monthly returns;
- R histogram and quantiles, exit reasons;
- drawdown episodes (depth, duration, time under water).

**Uncertainty**
- a bootstrap 95% interval of the mean R and of the mean return per trade (10,000 resamples, seed 7);
- a moving-block bootstrap of the Sharpe ratio (7-day blocks).

**Verdict**
- `insufficient_trades` below 30 trades;
- `positive_expectancy_evidence` only when the whole interval is above 0 and the net return is positive;
- `no_evidence_of_edge` otherwise.

## 6. Commands

```bash
docker compose run --rm dev python -m app.backtest protocol            # print the protocol and its sha256
docker compose run --rm dev python -m app.backtest protocol --lock     # freeze it (once, before the test period)
docker compose run --rm dev python -m app.backtest plan --periods train,validation --out results.json
docker compose run --rm dev python -m app.backtest plan --periods train,validation,test --out results.json
docker compose run --rm dev python -m app.backtest plan ... --variant no_account_halts    # diagnostic
docker compose run --rm dev python -m app.backtest verify --cuts 3    # look-ahead + deterministic replay
docker compose run --rm dev python -m app.backtest report --results results.json --out tables.md
docker compose run --rm dev python scripts/bench_backtest.py
```

A full plan builds the signals once: about 2 minutes for the SMC history, about 1.5 minutes with ML. It then runs each period in 0.1–1 s.

## 7. Known limitations

- **Single instrument.** The engine supports several symbols, but the strategies and data cover SOL/USDT only.
- **OHLC only.** Ambiguity is resolved conservatively (EXECUTION_MODEL §5). A tick-level or 1m replay would remove it.
- **Constant costs.** There is no order-book depth, no fee tiers or maker rebates, and no historical funding. Futures funding is a constant charged adversely.
- **Drawdown halt.** In a backtest it lasts to the end of the run, because no operator is present. Sizing to the remaining drawdown room can also "freeze" an account just above the limit: every new position would be below the instrument minimum. Both are reported (`first_rejection`, `position_below_minimum:drawdown_room`).
- **Leverage.** It only reduces the margin used. Position size stays capped at 1 × equity, because the Phase 8 engine refuses leverage.
- **ML periods.** The ML strategies can be evaluated only on the 9-month test period: earlier periods are in-sample for the refit model. This keeps their trade counts small.
