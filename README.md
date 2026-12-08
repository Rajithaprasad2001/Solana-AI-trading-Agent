# SOL/USDT quantitative research and paper-trading platform

A research platform for SOL/USDT on Binance **public** market data. It covers feature engineering, an ML engine, Smart Money Concepts analysis, a signal engine, a risk engine, an event-driven backtester and paper trading. Phase 10 adds PostgreSQL persistence and a read-only REST API.

> **Research and paper trading only.**
> - No real orders are ever placed. No authenticated exchange client exists.
> - `LIVE_TRADING_ENABLED=true` stops the program from starting.
> - Backtest results are research records. No strategy has shown statistically supported profitability (see `docs/reports/phase9_backtest_results.md`).

## Quick start (Docker)

```bash
docker compose build dev
docker compose run --rm dev pytest                       # offline test suite (no database needed)
docker compose run --rm dev python -m app.data backfill --timeframe 1h 4h 1d --days 730
docker compose run --rm dev python -m app.backtest plan --periods train,validation --out results.json
docker compose run --rm dev python -m app.paper init --name demo        # virtual account, kill switch DISABLED
```

**Optional (Phase 10): PostgreSQL and the read-only API.** Copy `.env.example` to `.env` and set a password, then:

```bash
docker compose up -d db
docker compose run --rm dev python -m app.db upgrade
docker compose up -d api                                  # http://127.0.0.1:8000/docs
docker compose run --rm dev pytest -m postgres            # uses temporary test databases
```

## Documentation

| Topic | Document |
|---|---|
| Architecture, design decisions, all commands | `ARCHITECTURE.md` |
| Phase log and status | `DEVELOPMENT_PROGRESS.md` |
| Market data, features, ML, SMC, signals | `docs/DATA_SNAPSHOTS.md`, `docs/FEATURES.md`, `docs/ML.md`, `docs/SMC.md`, `docs/SIGNALS.md` |
| Risk engine | `docs/RISK.md`, `docs/RISK_CONFIG.md` |
| Backtesting and paper trading | `docs/BACKTESTING.md`, `docs/EXECUTION_MODEL.md`, `docs/BACKTEST_PROTOCOL.md`, `docs/PAPER_TRADING.md` |
| Database and API | `docs/DATABASE.md`, `docs/API.md`, `docs/PHASE10_IMPLEMENTATION.md` |

## Security notes

- **Secrets stay local.** `.env` is git-ignored. Market data needs no API key. If you add one, make it read-only, with no trading and no withdrawal permissions.
- **Not reachable from the network.** PostgreSQL publishes no port. The API listens on `127.0.0.1` only and has no authentication yet, so do not expose it.
