# Legacy modules

Superseded code kept for reference. Nothing in the application imports from here.

| File | Replaced by | Phase | Why |
|---|---|---|---|
| `features/indicators.py` | `app/features` (indicators + `sol_ta` schema; target labels move to Phase 5) | 4 | Script that built `data/sol_features.csv` from yfinance data with its own copy of every indicator. |
| `data/collector.py` | `app/data` (`python -m app.data backfill`) | 3 | Used yfinance (USD volume) while live used Binance (SOL volume) — audit C3. `yfinance` is not installed in the dev image. |

Run from the project root if ever needed (requires `pip install yfinance`):
`python legacy/data/collector.py` (writes `data/sol_usd_1h.csv`).
