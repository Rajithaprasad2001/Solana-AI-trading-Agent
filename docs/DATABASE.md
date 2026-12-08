# Database (Phase 10)

PostgreSQL 16 with SQLAlchemy 2.x, Alembic and psycopg 3. The database is **opt-in**. Without it, everything from Phases 0–9 works exactly as before:
- backtests read the Parquet cache and snapshots;
- paper accounts use SQLite by default.

## 1. Architecture

```
Parquet cache ──(python -m app.db import-candles, read-only)──────────────► market_candles
phase9_backtest_results.json ──(import-backtests, read-only)───────────────► backtest_runs
PaperTrader ──(--store postgres: one transaction per candle)──► paper_state, paper_events, paper_decisions,
                                                                trading_signals, paper_orders, paper_fills,
                                                                paper_trades, portfolio_snapshots
FastAPI (/api/v1, READ ONLY transactions) ◄──────────────────────────────── all tables
```

| Module | Role |
|---|---|
| `app/db/config.py` | `DATABASE_URL` and pool settings from the environment. The password is masked everywhere (`***`). Only `postgresql+psycopg` URLs are accepted. |
| `app/db/session.py` | Engine with a connection pool, `session_scope` (commit or rollback), `READ ONLY` sessions, `ping` |
| `app/db/models.py` | SQLAlchemy 2.x declarative models, the source of the schema |
| `app/db/migrations/` | Alembic environment and versions. `0001` creates the schema. |
| `app/db/importers.py` | Imports candles and backtest results. Idempotent; conflicts are refused. |
| `app/db/timeutil.py` | Exact epoch-milliseconds ↔ UTC `datetime` conversion |
| `app/paper/pg_store.py` | `PostgresPaperStore`: the Phase 9 paper store contract on PostgreSQL |

**Isolation.** The simulation core never imports the database. `app.backtest`, `app.risk`, `app.signals`, `app.features`, `app.smc`, `app.ml` and `app.data` contain no SQLAlchemy, Alembic, psycopg or FastAPI import. `test_simulation_core_has_no_database_dependency` enforces this. A backtest therefore gives the same result with or without a database.

## 2. Conventions

| Topic | Rule |
|---|---|
| Money, prices, quantities | Unconstrained `NUMERIC`, read as Python `Decimal`. Values are stored exactly as given, with no fixed scale and no rounding. The test `test_decimal_precision_is_exact` checks 27 decimal places. No float column holds money. |
| Time | `TIMESTAMPTZ`. Every connection runs with `timezone=UTC`. Phase 9 integer milliseconds are converted exactly (no float arithmetic). Naive datetimes are refused. |
| Natural keys | They are kept and made UNIQUE. A duplicate is **refused**, and the whole transaction rolls back. Nothing is overwritten silently. |
| JSONB | Holds the original record: signal evidence, events, trade records, metrics. JSON cannot represent NaN or Infinity, so those are stored as the strings `"NaN"` and `"Infinity"`. |
| Deletes | Every foreign key is `ON DELETE RESTRICT`, so an account with history cannot be deleted. |

## 3. Schema (migration `0001`)

| Table | Unique keys | Foreign keys | Content |
|---|---|---|---|
| `market_candles` | (symbol, timeframe, open_time) | – | Closed OHLCV candles. CHECKs: valid OHLC, volume ≥ 0, close_time > open_time. |
| `trading_signals` | signal_id | – | One signal-engine output, independent of any account. Holds levels, R:R, model id, feature schema id, config id, content hash, and the full signal in `evidence` JSONB. `status` is `actionable` or `hold`. |
| `paper_accounts` | name | – | Mode (spot or futures), strategy, config ids, initial balance, meta. CHECK `real_orders = false`. |
| `paper_state` | account_id (PK) | → paper_accounts | The restart point: full simulation state after the last committed candle, and health. |
| `paper_events` | (account_id, seq) | → paper_accounts | The Phase 9 event log, one row per event, with the deterministic sequence number |
| `paper_decisions` | (account_id, close_time) | → paper_accounts, → trading_signals | The decision at each close, and what this account did with it (`outcome`: hold, approved, rejected, ignored:…) |
| `paper_orders` | (account_id, order_id) | → paper_accounts, → trading_signals | **Simulated** orders. Status goes from submitted to filled, partially_filled, rejected or cancelled. An entry order must have a signal. |
| `paper_fills` | (account_id, fill_id), (account_id, event_seq) | → paper_accounts, → paper_orders, → paper_events | **Simulated** fills: price, market price, fee, slippage, intrabar flag |
| `paper_trades` | (account_id, position_id) | → paper_accounts | Closed positions with full provenance (`data` = the Phase 9 trade record) |
| `portfolio_snapshots` | (account_id, timestamp) | → paper_accounts | Cash, equity, realized and unrealized PnL, exposure and drawdown at each close. Open positions are in JSONB. |
| `backtest_runs` | run_id, import_key | – | One backtest **execution**. Details in the next paragraph. |
| `system_events` | – | – | event_type, severity (CHECK), message, `metadata` JSONB |

**Backtest run identity.** `run_id` is a new UUID for every execution. `protocol_hash`, `dataset_fingerprint` and `result_fingerprint` are stored separately and are **not** unique, so an identical configuration can be recorded many times without losing history. `import_key` (file sha256 + period/mode/strategy/variant) makes re-importing the same results file a no-op rather than a duplicate.

### Why some keys are per account

| Key | Reason |
|---|---|
| `order_id` | Deterministic in Phase 9: `ord:<signal_id>`. Two paper accounts that receive the same signal produce the same order id, so it is unique per account. |
| `position_id` | Derived from the order id, so it is unique per account for the same reason. |
| `fill_id` | `fill:<account>:<event seq>`, so it is deterministic and unique per account. |
| `signal_id` | Includes the engine config id and does not depend on the account, so it is unique globally. Storing the same `signal_id` again is accepted only if the content hash is identical. Different content is refused. |

### Fills without an order

Stop-loss, take-profit and liquidation fills come from a position's levels. They are not order fills (Phase 9 model), so their `order_id` is NULL. A CHECK allows NULL only for those three reasons.

## 4. Paper persistence (`PostgresPaperStore`)

It implements the same contract as the SQLite `PaperStore`, so `PaperTrader` and `Simulation` are unchanged.

| Guarantee | Mechanism |
|---|---|
| One candle = one transaction | The following are written in one `session_scope`: state, events, signal, decision, orders, order status changes, fills, trades and snapshot. An error anywhere rolls all of them back. The crash tests check this. |
| No double processing | `expected_last_ts` is compared under `SELECT … FOR UPDATE` on `paper_state`. |
| No duplicates | UNIQUE keys listed above. The error names the constraint, for example `uq_paper_orders_account_id_order_id`. |
| One writer per account | `pg_try_advisory_lock(sha256(account))`, held for the whole step |
| Restart recovery | `paper_state.state` is the full simulation state. A new process continues from the last committed candle. |
| Same results as SQLite | `test_postgres_store_equals_sqlite_store_and_the_backtester` runs the same candles through both stores and the backtester, in spot and futures, over several restarts. State, events, trades, equity, decisions and monitoring output are all identical. |

## 5. Installation and startup

```bash
cp .env.example .env            # then set POSTGRES_PASSWORD and the same password in DATABASE_URL
#   python -c "import secrets; print(secrets.token_urlsafe(24))"
docker compose up -d db                                # postgres:16-alpine, named volume pgdata, health check
docker compose run --rm dev python -m app.db upgrade   # apply migrations
docker compose run --rm dev python -m app.db current   # {"ok": true, "revision": "0001"}
```

- **Not public.** The `db` service publishes **no port**. Only containers on the compose network can reach it, at host `db`.
- **Password required.** With no `POSTGRES_PASSWORD`, the server refuses to start. Host authentication uses scram-sha-256.
- **Never committed.** `.env` is git-ignored.

## 6. Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | quant / (none) / quant_platform | Used by the `db` container |
| `DATABASE_URL` | (none) | `postgresql+psycopg://USER:PASSWORD@db:5432/quant_platform` |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | 5 / 5 | Connection pool |
| `DB_POOL_TIMEOUT` / `DB_POOL_RECYCLE` | 10 s / 1800 s | |
| `DB_STATEMENT_TIMEOUT_MS` | 30000 | Server-side statement timeout |
| `DB_CONNECT_TIMEOUT` | 5 s | |
| `TEST_DATABASE_URL` | (falls back to `DATABASE_URL`) | Server used for the temporary test databases |

## 7. Migration and import commands

```bash
docker compose run --rm dev python -m app.db upgrade [REV]          # default head
docker compose run --rm dev python -m app.db downgrade base --yes   # drops ONLY the Phase 10 tables
docker compose run --rm dev python -m app.db current
docker compose run --rm dev python -m app.db import-candles --timeframes 1h,4h,1d
docker compose run --rm dev python -m app.db import-backtests --results docs/reports/phase9_backtest_results.json
docker compose run --rm dev python -m app.paper init --name demo --store postgres     # paper account in PostgreSQL
```

**New migration:**
1. Change `app/db/models.py`.
2. Run `docker compose run --rm dev alembic revision --autogenerate -m "..."`.
3. Review the generated file.
4. Run the tests. `test_models_and_migrations_do_not_diverge` fails if models and migrations differ.

**Migrations are additive.** A downgrade without `--yes` is refused, and it never touches files or tables it did not create (tested).

**Never touched by importers.** The importers only read the Parquet cache and the results JSON. A candle that is already stored with **different** values aborts the whole import (`ImportConflict`); nothing is overwritten.

## 8. Testing

```bash
docker compose up -d db
docker compose run --rm dev pytest -m postgres
```

- **Temporary database.** Each session creates a fresh `qp_test_<random>` database and drops it afterwards (`WITH (FORCE)`). The migration tests get their own databases.
- **Guards.** Names are checked for the `qp_test_` prefix before any `TRUNCATE` or `DROP`. The configured `quant_platform` database is never written to by the tests.
- **Default run.** The default `pytest` run (`-m "not network and not postgres"`) needs no database.

## 9. Known limitations

- **No SQLite migration path yet.** Existing SQLite paper accounts are not migrated to PostgreSQL. New PostgreSQL accounts start fresh.
- **Backtests are recorded by import.** The backtest runner does not write to the database during a run. Results are recorded from the results JSON, and the imported metrics are the rounded values of that compact file.
- **Partitioning and retention.** None yet for `paper_events` and `portfolio_snapshots`, which grow by about 3 and 1 rows per hour per account.
- **Single database role.** The API's read-only guarantee comes from READ ONLY transactions plus GET-only routes. A dedicated read-only role is recommended for production.
- **No backups.** The `pgdata` volume is not backed up automatically (see PHASE10_IMPLEMENTATION.md, remaining work).
