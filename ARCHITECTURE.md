# Architecture

This document describes the current state and is updated each phase. For the original findings, see `PROJECT_AUDIT.md`. For the phase log, see `DEVELOPMENT_PROGRESS.md`.

**Safety invariants**
- Research and paper trading only. `Settings` raises an error if `LIVE_TRADING_ENABLED=true`.
- The platform uses public market-data endpoints only. No API key is passed to ccxt, and no code exists to place orders, read balances or make withdrawals.

## 1. Layout

```
app/                      new modular code (grows phase by phase)
├── config.py             env-based Settings (DATA_CACHE_DIR, SYMBOL, BACKFILL_DAYS, ...)
├── core/logging.py       structured "event key=value" logging, UTC
└── data/                 Phase 3: centralized market data service
    ├── timeframes.py     5m 15m 1h 4h 1d → milliseconds; epoch-grid alignment
    ├── exchange.py       ccxt adapter (the ONLY ccxt-aware module) + retry/backoff
    ├── validation.py     strict candle validation, gap detection
    ├── store.py          Parquet cache, atomic writes, embedded metadata
    ├── service.py        MarketDataService: backfill / update / read
    └── __main__.py       CLI: python -m app.data {backfill,update,info}

legacy root modules       main.py, live_feed.py, ai/, strategy/, backtest/, paper/, gui/
                          (replaced progressively; see PROJECT_AUDIT.md §8)
legacy/                   superseded files, kept for reference
tests/                    pytest; tests/network/* run only with -m network
```

## 2. Market data flow (Phase 3)

```
Binance public REST
      │  ccxt.fetch_ohlcv (paginated, 1000/page)
      ▼
CcxtExchangeSource ── retries ccxt.NetworkError (timeouts, 5xx, rate limit)
      │                 exponential backoff 1s→30s, ≥5s on rate limit / DDoS
      │                 fails fast on BadSymbol / bad request
      ▼
validate_candles ──── drop forming candle (open + tf > now)
      │                 REJECT: NaN/inf, price ≤ 0, volume < 0, broken OHLC,
      │                         off-grid timestamp, conflicting duplicates
      │                 dedupe identical duplicates · report gaps (never fill)
      ▼
merge_candles ─────── union by timestamp with existing cache (revisions logged)
      ▼
validate_candles ──── whole merged series re-validated before every write
      ▼
ParquetCandleStore ── data/cache/<exchange>/<BASE_QUOTE>/<tf>.parquet (zstd)
                      atomic tmp+rename · metadata in Parquet key-value footer
      ▼
MarketDataService.get_candles / get_latest_closed
      ├─► live_feed.get_market_data → legacy create_features → predictor (today)
      ├─► centralized feature module (Phase 4)
      └─► training + backtesting (Phases 5, 8)
```

### Candle schema (canonical)

| column | dtype | meaning |
|---|---|---|
| `timestamp` | int64 | candle **open** time, UTC epoch ms, multiple of the timeframe |
| `open, high, low, close` | float64 | quote currency (USDT) |
| `volume` | float64 | **base asset** units (SOL) |
| `datetime` | datetime64[UTC] | added on read, derived from `timestamp` |

### Cache metadata (per file)

`symbol, timeframe, source, source_library, timestamp_convention, volume_unit, rows, first/last(_timestamp), gap_count, missing_candles, largest_gap_candles, updated_at, schema_version`

### Download behaviour

- **Backfill** downloads only ranges that are not cached yet: older history before `first_timestamp` and new candles after `last_timestamp`.
- **Update** fetches from `last_timestamp + tf`. A no-op update costs one request and does not rewrite the file.
- Each (exchange, symbol, timeframe) has exactly one file, so the cache never holds a second copy of the same history.

## 3. Design decisions

| # | Decision | Reason |
|---|---|---|
| D1 | New code lives in an `app/` package. Legacy modules stay until replaced. | Allows an incremental refactor without breaking `main.py`. |
| D2 | Corrupted candles raise an error and are not dropped. | "Never silently accept corrupted data." A loud failure is safer than a silent hole. |
| D3 | Gaps are reported, never interpolated. | Invented prices would leak into features and backtests. The feature engine (Phase 4) decides how to treat gaps. |
| D4 | The forming candle is dropped inside validation. | Every consumer gets closed candles only (audit C5), regardless of call site. |
| D5 | Parquet via `pyarrow` (~170 MB installed) rather than `fastparquet` (~16 MB). | pandas has deprecated its fastparquet engine. pyarrow is the supported path. |
| D6 | Volume is stored in base units and recorded in metadata. | Prevents a repeat of audit C3. Phase 4 features will use volume ratios and z-scores, not raw volume. |
| D7 | On overlap, the newer fetch wins and the change is logged as `store.revised_candles`. | Exchanges occasionally revise recent bars. A warning keeps the change visible. |
| D8 | `CcxtExchangeSource.now_ms()` uses the host clock. | The closed-candle cut-off depends on it, so a skewed clock is a risk. Phase 13 adds a clock-skew health check. |

## 4. Running

```bash
docker compose run --rm dev pytest                      # offline suite
docker compose run --rm dev pytest -m network           # live Binance checks
docker compose run --rm dev python -m app.data backfill --timeframe 1h 4h 1d --days 730
docker compose run --rm dev python -m app.data update --timeframe 1h
docker compose run --rm dev python -m app.data info --timeframe 1h
docker compose run --rm dev python main.py              # hourly paper-only loop
```
