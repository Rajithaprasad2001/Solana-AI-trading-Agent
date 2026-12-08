# Phase 10 implementation: PostgreSQL and FastAPI backend foundation

Branch `feature/phase10-backend`, based on `ac87fe7` (Phase 9). **Simulation and research only**: there is no exchange order path, no authenticated exchange client, and no write endpoint.

## 1. What was built

| Area | Result |
|---|---|
| Database layer | `app/db/`: env-based configuration with the password masked, a pooled engine (UTC, statement timeout), `session_scope` transactions, READ ONLY sessions, SQLAlchemy 2.x models, Alembic migration `0001`, importers, CLI |
| Schema | 12 tables (`docs/DATABASE.md` §3): NUMERIC money, TIMESTAMPTZ, unique natural keys, foreign keys with RESTRICT, CHECKs (`real_orders = false`, valid OHLC, statuses) |
| Paper persistence | `PostgresPaperStore`, the Phase 9 store contract on PostgreSQL: one transaction per candle, `FOR UPDATE` stale-writer check, an advisory lock per account, and duplicate refusal. Opt-in with `--store postgres`; **SQLite stays the default**. |
| API | `app/api/`: FastAPI `/api/v1` with 12 GET endpoints, Pydantic schemas, dependency-injected READ ONLY sessions, central error handling, request ids, structured access logs, security headers, environment-based CORS, OpenAPI docs |
| Docker | `db` (postgres:16-alpine, named volume, health check, no published port) and `api` (same image, waits for a healthy db, `127.0.0.1:8000` only). The existing `dev` service is unchanged. |
| Tests | 12 new offline tests and 57 PostgreSQL tests on temporary `qp_test_*` databases |
| Docs | `docs/DATABASE.md`, `docs/API.md`, this file, a new `README.md`; `ARCHITECTURE.md` (layout, flow 2h, D60–D65), `docs/PAPER_TRADING.md` and `DEVELOPMENT_PROGRESS.md` updated |

## 2. Integration with Phase 9 (behaviour unchanged)

| Change to existing code | Why | Effect on SQLite and results |
|---|---|---|
| `PaperStore`: `name`, `backend`, and named reads (`equity_series`, `recent_trades`, `latest_decision`, `latest_event`, `tail_events`, `tail_trades`, `count`); `commit_candle(..., signal=None)` | Callers no longer send raw SQL, so the PostgreSQL store can implement the same interface | Same queries as before; `signal` is ignored by SQLite |
| `PaperTrader.process` passes `signal=<full signal record>` | The PostgreSQL store keeps the original signal evidence | None |
| `recent_risk_decision`, `monitor.status` use the named reads; `status` adds `account.store` | Backend-neutral monitoring | Same values, one extra field |
| `python -m app.paper ... --store sqlite\|postgres` (default sqlite) | Opt-in PostgreSQL | Existing commands and output unchanged |
| `requirements*.txt`, `constraints.txt` | SQLAlchemy 2.1.10, alembic 1.20.1, psycopg[binary] 3.3.10, fastapi 0.165.2, uvicorn 0.56.0; httpx 0.29.0 (dev) | Image grew by about 19 MB of content (251 MB to 270 MB) |
| `pytest.ini` | `postgres` marker, excluded from the default run like `network` | Default run needs no database |
| `.env.example` | PostgreSQL and API variables, with no real password | – |
| `compose.yaml` | `db` and `api` services and the `pgdata` volume added | `dev` unchanged |

Not modified:
- `app/backtest`, `app/risk`, `app/signals`, `app/features`, `app/smc`, `app/ml`, `app/data`;
- the frozen protocol and every Phase 5–9 report;
- `ai/sol_model.joblib` and the model registry.

## 3. Conflicts found and how they were resolved

| # | Conflict | Resolution |
|---|---|---|
| C1 | Stop-loss, take-profit and liquidation fills have no order in Phase 9 | `paper_fills.order_id` is nullable, CHECKed to allow NULL only for those reasons; `position_id` and the `event_seq` foreign key are always present |
| C2 | Phase 9 has no fill id | `fill_id = fill:<account>:<event seq>`: deterministic, unique per account |
| C3 | Phase 9 times are integer milliseconds | TIMESTAMPTZ with exact conversion; naive datetimes are refused |
| C4 | Phase 7 signal prices are floats | Stored as NUMERIC from the float's shortest round-trip representation; the full signal is kept in JSONB |
| C5 | Monitoring code sent raw SQLite SQL | Replaced by named store methods (same results) |
| C6 | `order_id = ord:<signal_id>` is not unique across accounts | Uniqueness is (account, order_id) and (account, position_id). Signals are account-independent and unique by `signal_id`; a re-insert must carry the same content hash or it is refused. |
| C7 | A backtest result fingerprint cannot identify an execution | `run_id` is a UUID per execution; fingerprints and the protocol hash are separate, non-unique columns; `import_key` prevents duplicate imports |
| C8 | The file lock does not protect a database | PostgreSQL advisory lock per account, plus `expected_last_ts` under `FOR UPDATE` |

## 4. Verification

| Check | Result |
|---|---|
| Existing offline suite (Phases 0–9) | See the final report: every pre-existing test passes |
| Network suite (`-m network`, live Binance public data) | See the final report |
| PostgreSQL suite (`-m postgres`, temporary databases) | 57 passed |
| SQLite = PostgreSQL = backtester (spot and futures, four restarts) | Identical state, events, trades, equity, decisions and monitoring output |
| Phase 9 plan re-run (22 configured + 16 diagnostic runs) | **38/38 identical** result fingerprints, net returns and trade counts; protocol sha256 unchanged |
| `ai/sol_model.joblib` sha256 | `6590e3f8…941a`, unchanged |
| Reports, protocol and `docs/ML.md` | No diff against `ac87fe7` |
| Secrets | `.env` git-ignored and not staged; no password in code, logs or errors (tests) |
| Live containers | `db` healthy, no published port; `api` answers on 127.0.0.1:8000 but not on the LAN address; POST returns 405 |
| Temporary test databases | All dropped after the run |

## 5. Known limitations

- **No production-grade security.** The API has no authentication, rate limiting or TLS. It is bound to localhost. The read-only guarantee comes from GET-only routes plus READ ONLY transactions, not from a separate database role.
- **No SQLite-to-PostgreSQL migration tool** for existing paper accounts.
- **The backtest runner does not write to the database during a run.** Results are recorded by importing the results JSON, whose metrics are rounded.
- **No partitioning, retention, backups or connection-level TLS for PostgreSQL yet.**
- **Offset pagination only; no WebSocket streams.**

## 6. Remaining work for Phase 11

1. Authentication (API keys or OIDC behind a reverse proxy), rate limiting, TLS, and a dedicated read-only database role for the API.
2. Optional direct recording of backtest runs from `python -m app.backtest plan --record` (full-precision metrics), and a tool to migrate SQLite paper accounts.
3. A worker or scheduler service for `python -m app.paper run --store postgres`, with `system_events` written by it.
4. WebSocket or SSE streams for market data and portfolio updates, and cursor pagination.
5. Backups (scheduled `pg_dump`), retention for `paper_events`, and monitoring of database health.
6. The dashboard (Phase 11–12) on top of these read-only endpoints.
