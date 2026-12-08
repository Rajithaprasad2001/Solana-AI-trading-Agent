# REST API (Phase 10, read-only)

FastAPI application `app/api/main.py`. Base path `/api/v1`. OpenAPI documentation is at `/docs`, `/redoc` and `/openapi.json`.

**Read-only by construction**
- Every route is `GET`. A test checks the OpenAPI document.
- Every request runs in a PostgreSQL `READ ONLY` transaction, so the database refuses writes even if code tried one.
- There is no route that creates, changes, cancels or sends an order. There is none that changes a paper account or its kill switch: those commands stay in the CLI (`python -m app.paper`).
- The API package imports no exchange client.

## 1. Running

```bash
docker compose up -d db
docker compose run --rm dev python -m app.db upgrade
docker compose up -d api          # waits for a healthy database; listens on 127.0.0.1:8000 only
open http://127.0.0.1:8000/docs
```

The port is bound to the loopback interface, so other machines cannot reach it. For remote access, put an authenticating reverse proxy in front (see limitations).

## 2. Conventions

| Topic | Rule |
|---|---|
| Decimals | Prices, quantities, money and returns are **JSON strings** (`"95.537745"`). They are exact; convert with a decimal library, not a float. |
| Times | ISO 8601 UTC (`2026-03-06T16:00:00Z`). Query parameters `start` (inclusive) and `end` (exclusive) must include a timezone. |
| Pagination | `limit` 1–500 (default 50) and `offset` ≥ 0. Response: `{"items": [...], "page": {"limit", "offset", "total", "next_offset"}}`. `next_offset` is `null` on the last page. The order is deterministic (newest first unless stated). |
| Filters | Only the whitelisted parameters listed below, each validated by a pattern or enum. No client-supplied SQL, column names or sort expressions. |
| Errors | `{"error": {"code", "message", "request_id", "details"?}}`. Validation errors list only `loc`, `msg` and `type`; the rejected input is not echoed back. Stack traces, SQL and connection strings never appear. |
| Request id | Send `X-Request-ID` (8–64 safe characters) or receive a generated one. It is in every response and every log line. |
| Headers | `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store` |

| Status | Code | When |
|---|---|---|
| 404 | `not_found` | Unknown symbol, signal, run or account |
| 405 | `method_not_allowed` | Any non-GET request |
| 422 | `validation_error`, `invalid_range` | Bad parameter, or start ≥ end |
| 500 | `internal_error` | Unexpected error. Details are only in the server log, tagged with the request id. |
| 503 | `database_unavailable`, `database_not_configured` | PostgreSQL unreachable, or `DATABASE_URL` missing |

## 3. Endpoints

| Method and path | Parameters | Returns |
|---|---|---|
| `GET /api/v1/health` | – | Liveness without database access: status, version, time, `read_only: true`, `real_orders: false` |
| `GET /api/v1/health/db` | – | Database reachability and migration revision against the expected head. Returns 503 when unreachable or behind. |
| `GET /api/v1/market-data` | – | Stored candle series: symbol, timeframe, count, first and last open time |
| `GET /api/v1/market-data/{symbol}` | `timeframe` (1h), `start`, `end`, `order` (desc or asc), `limit`, `offset` | Closed candles. `symbol` can be `SOLUSDT`, `SOL-USDT` or `SOL_USDT`. |
| `GET /api/v1/signals` | `symbol` (`SOL/USDT`), `timeframe`, `direction` (BUY, SELL, HOLD), `status` (actionable, hold), `strategy`, `start`, `end`, paging | Signal-engine outputs: levels, R:R, confidence, model id, config ids, content hash |
| `GET /api/v1/signals/{signal_id}` | – | One signal with its full original `evidence` |
| `GET /api/v1/portfolio` | `account` (optional) | Paper accounts, each with config ids, last processed close, kill switch state, latest snapshot (open positions included) and health |
| `GET /api/v1/portfolio/history` | `account` (required), `start`, `end`, paging | Portfolio snapshots: cash, equity, realized and unrealized PnL, exposure, drawdown |
| `GET /api/v1/backtests` | `strategy`, `mode`, `period`, `variant`, `status`, `protocol_hash`, paging | Backtest runs: run id, protocol hash, dataset fingerprint, result fingerprint, balances, return, drawdown, trades, verdict |
| `GET /api/v1/backtests/{run_id}` | – | One run, with full `metrics` and `details` |
| `GET /api/v1/paper/orders` | `account`, `status`, `kind` (entry, exit), `signal_id`, `start`, `end`, paging | **Simulated** orders (`simulated: true`) |
| `GET /api/v1/paper/fills` | `account`, `order_id`, `position_id`, `reason` (entry, stop_loss, take_profit, liquidation, time_exit, opposite_signal, end_of_data), `start`, `end`, paging | **Simulated** fills with fee and slippage |

**Example**

```bash
curl -s "http://127.0.0.1:8000/api/v1/backtests?strategy=ml_smc&period=test&mode=spot&variant=configured"
# {"items":[{"run_id":"…","net_return":"-0.011262","total_trades":15,"verdict":"insufficient_trades",…}],
#  "page":{"limit":50,"offset":0,"total":1,"next_offset":null}}
```

Backtest numbers are research records. The verdicts follow the pre-registered Phase 9 rule; **no profitability is claimed**.

## 4. Configuration

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | (required for data endpoints) | See `docs/DATABASE.md` |
| `API_CORS_ORIGINS` | empty (no cross-origin access) | Comma-separated exact origins, for example `http://localhost:5173`. `*` is refused. Only `GET` is allowed, with no credentials. |
| `API_DOCS_ENABLED` | true | Set to false to hide `/docs` and `/openapi.json` |
| `LOG_LEVEL` | INFO | |
| `LIVE_TRADING_ENABLED` | false | `true` stops the API from starting, as it does for every other entry point |

**Logging.** Structured `key=value` lines in UTC. The access log records method, path, status, duration and request id. Query strings, bodies and database passwords are never logged; parameters are hidden from SQL errors.

## 5. Testing

```bash
docker compose run --rm dev pytest tests/api          # no database needed
docker compose run --rm dev pytest -m postgres         # against temporary qp_test_* databases
```

Covered:
- health and database health;
- read-only route surface;
- pagination walk-through and every filter;
- 12 invalid requests (422);
- 404s, 405s, a safe 500, and a 503 without credentials in the body;
- CORS;
- the READ ONLY transaction;
- exact decimal strings.

## 6. Known limitations

- **No authentication or rate limiting yet.** The API is bound to localhost. Production needs an authenticating proxy, TLS and a dedicated read-only database role. This phase does **not** claim production-grade security.
- **Offset pagination.** Deep offsets are capped at 1,000,000; cursor pagination is not implemented.
- **No WebSocket streams yet** (planned with the dashboard phases).
- **Synchronous endpoints.** They run in FastAPI's thread pool on a pool of 5 + 5 connections, which is enough for a single-user research dashboard.
