# Paper trading (Phase 9)

`app/paper/` runs the full chain on **live Binance public market data** with a **virtual** portfolio:

```
public klines (ccxt, no API key) → cache → features → SMC → ML (veto) → signal engine
    → RISK ENGINE (kill switch) → simulated execution (docs/EXECUTION_MODEL.md) → persistent virtual portfolio
```

It never sends an exchange order. The package has no authenticated exchange client, no ccxt import, and no order, balance or fund-transfer code; a test enforces this (`test_paper_code_has_no_exchange_order_path`). The only network calls are the public klines and the optional public ticker used for display.

## 1. How it works

- **One candle at a time.** `PaperTrader` runs the same `Simulation` as the backtester. Each step:
  1. refreshes the public candle cache;
  2. finds every 1h candle that closed since the last processed one;
  3. computes the signal decided at each close (`LiveSignalProvider`, which replays the dedupe window exactly);
  4. processes the candles in order.
- **Same timing as the backtest.**
  - An order created at a close fills at the next candle's open.
  - Stops and targets are evaluated on each closed candle.
  - Prices and decisions are the same as in a backtest over the same data.
  - The difference is detection time: a stop is seen at the candle close, up to one hour after a live stop order would have fired.
- **Default strategy.** The default is `ml_smc`: the Phase 7 default, with ML as a research-candidate veto. `smc_only` is also available. The ML model is the registered candidate chosen by the Phase 7 rule. Nothing is trained, promoted or deployed, and `ai/sol_model.joblib` is not used.
- **Kill switch DISABLED at start.** Until an operator runs `enable`, every signal is evaluated and rejected with `kill_switch_disabled`. Open positions are still managed (stops, targets). Halts persist: daily loss (auto-released at the next UTC midnight), drawdown and manual kill (released only by `resume`).

## 2. Persistence and restart safety

The state lives in `data/paper/<name>.sqlite` (git-ignored). This is the stdlib SQLite store used until the PostgreSQL phase.

| Table | Content |
|---|---|
| `state` | the full simulation state (account, positions, pending orders, risk monitor, kill switch, submitted order ids) and the last processed candle close |
| `events` | every event with its simulation timestamp and the wall-clock `recorded_at` |
| `orders` | every submitted order; `order_id` is the PRIMARY KEY (derived from the signal id) |
| `trades` | closed trades with full provenance |
| `equity` | equity, balance, exposure, drawdown at each candle close |
| `decisions` | the signal decision at each candle close (current signal for monitoring) |
| `health` | last step, data lag, staleness, last error |
| `meta` | configuration (backtest config, risk config, ids), strategy, start time |

**Guarantees.** Each is tested in `tests/backtest/test_paper.py`.

| Guarantee | Mechanism |
|---|---|
| No lost state on restart | Each candle is committed in one transaction (`synchronous=FULL`, WAL). A restarted process continues from the last committed candle. Candles missed while down are processed in order. The result equals an uninterrupted run and equals the backtester. |
| No half-processed candle | A crash inside the commit rolls everything back. The candle is processed again from the last committed state and produces the same events. |
| No duplicate orders | Submitted order ids are part of the state, and the simulation refuses a second order for the same signal id. The database also refuses a second row with the same `order_id`. Re-reading already processed candles is a no-op. |
| No concurrent writers | An exclusive non-blocking file lock is taken per step. A writer whose expected last candle is out of date is refused. |
| No accidental reset | `init` refuses to overwrite an existing account file. |

### PostgreSQL store (Phase 10, opt-in)

Add `--store postgres` to any command to keep the account in PostgreSQL (`DATABASE_URL`) instead of SQLite. The default stays `--store sqlite`.

- **Same contract, same results.** `PostgresPaperStore` keeps the same guarantees: one transaction per candle, refusal of stale writers, unique ids, one writer per account (via a PostgreSQL advisory lock), and accounts that are never overwritten. A test runs the same candles through both stores and the backtester; the results are identical.
- **Extra records.** It also keeps the full signal record, order status changes, individual fills and portfolio snapshots, for the read-only API.
- **Details:** see `docs/DATABASE.md`.

## 3. Commands

```bash
docker compose run --rm dev python -m app.paper init --name demo --balance 10000 --mode spot
docker compose run --rm dev python -m app.paper enable --name demo --by "<operator>" --reason "start paper session"
docker compose run --rm dev python -m app.paper step   --name demo         # process newly closed candles once
docker compose run --rm dev python -m app.paper run    --name demo --interval 60
docker compose run --rm dev python -m app.paper status --name demo [--live-price] [--json]
docker compose run --rm dev python -m app.paper events --name demo --tail 20
docker compose run --rm dev python -m app.paper trades --name demo
docker compose run --rm dev python -m app.paper kill   --name demo --by "<operator>" --reason "incident"
docker compose run --rm dev python -m app.paper resume --name demo --by "<operator>" --reason "reviewed"
```

`--mode futures` creates a simulated futures account: long and short, leverage 2 isolated, adverse funding.

## 4. Monitoring (`status`)

| Field | Content |
|---|---|
| `account` | mode, strategy, initial balance, equity, balance, available, realized and unrealized PnL, exposure, open risk, peak equity, fees, slippage, funding, trades; `real_orders: false` |
| `market` | last closed candle close and time; with `--live-price`, the public ticker price (display only, never used for fills) |
| `current_signal` | decision at the latest close: direction, levels, net R:R, confidence, reasons, model id |
| `last_risk_decision` | approved or rejected, with reason codes |
| `open_positions`, `pending_orders` | levels, quantity, unrealized PnL, provenance |
| `daily_performance` | daily equity and PnL (last 14 days) |
| `recent_trades` | the last 10 closed trades |
| `risk` | kill switch state and halts, trading allowed, losing streak, max drawdown |
| `health` | last step, data lag in minutes, `stale` (no new candle for more than 70 min), last error |

The same dictionary is meant to back the Phase 10 API and the Phase 11–12 dashboard.

## 5. Limitations

- **Stops and targets are evaluated on closed 1h candles.** The decision equals the backtest's, but it is detected up to an hour late.
- **No order book.** Fills follow the simulated execution model, not a real book.
- **One process per account.** There is no supervisor; run the loop under the container's restart policy or a scheduler.
- **The data refresh depends on Binance public endpoints.** Failures are recorded in `health`, and the account simply waits for the next candle.
