# Development Progress

Phase plan: see PROJECT_AUDIT.md §8. Each phase is reported before the next starts.

| Phase | Status | Commit |
|---|---|---|
| 0. Safety net (git, Docker, pinned deps) | ✅ Done | see log |
| 1. Audit | ✅ Done | baseline |
| 2. Critical fixes (C1, C2, C5, C7) | ⏳ Next | |
| 3–15 | Not started | |

## Phase 0 — 2026-12-07

- `git init`, baseline commit of the untouched prototype (27 files).
- Dev environment: `python:3.12-slim` image `solana-agent-dev:py312` (867 MB).
  Code is bind-mounted; run everything through `docker compose run --rm dev ...`.
- Dependencies: direct pins in `requirements.txt`, full transitive pins in `constraints.txt`.
- Decisions:
  - `scikit-learn==1.9.1` pinned to match the existing pickled model.
  - `xgboost-cpu` instead of `xgboost` (saves ~200 MB of CUDA libraries).
  - `yfinance` intentionally **not** installed: `data/collector.py` is superseded by the
    Binance data service in Phase 3 (train and live must share one source — audit C3).
  - Node.js deferred to Phase 12 (Docker-based).
- Verified in container: Python 3.12.16, model loads, Binance public OHLCV reachable,
  `LIVE_TRADING_ENABLED=false`.
