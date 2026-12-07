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
└── features/             Phase 4: centralized feature engineering (docs/FEATURES.md)
    ├── indicators.py     THE only indicator implementation (EMA, Wilder, RSI, MACD, BB, ATR, ADX, ...)
    ├── warmup.py         convergence-based warm-up lengths
    ├── definitions.py    feature registry + default params (generates the schema)
    ├── schema.py         versioned JSON schema: load, consistency check, hash, column validation
    ├── schemas/ta_v1.json  sol_ta@1.0.0 — 47 features (31 base 1h + 8 x {4h, 1d} context)
    ├── pipeline.py       compute_features / build_feature_frame / training_matrix / inference_row
    ├── multitimeframe.py leak-free alignment of closed higher-timeframe candles
    ├── service.py        FeatureService: build_dataset (history) / latest (live)
    ├── legacy.py         v0 27-feature set for the existing model, built from indicators.py
    └── __main__.py       CLI: python -m app.features {schema,stats,latest}
└── ml/                   Phase 5: ML engine + evaluation protocol (docs/ML.md)
    ├── costs.py          CostModel: fee + slippage per side → exact net long/short trade returns
    ├── labels.py         THE label definition (BUY 1 / HOLD 0 / SELL -1) from net 6h trade returns
    ├── dataset.py        MLDataset: valid features ∩ defined labels, fingerprinted
    ├── splits.py         chronological train/validation/test, time-based purging, forward CV, walk-forward
    ├── models.py         LogReg / RandomForest / XGBoost factories, grids, Always-HOLD + majority baselines
    ├── metrics.py        classification metrics (balanced acc., per class, confusion matrix, log loss, AUC)
    ├── trading.py        signal evaluation: threshold, next-open entry, fixed-horizon exit, costs, mark-to-market
    ├── experiment.py     pre-registered procedure: grid → threshold → CV → eligibility → single test → walk-forward
    ├── registry.py       ModelRegistry: versioned model.joblib + metadata.json, hash + schema checks on load
    ├── predictor.py      ModelPredictor for registered models (NOT wired to trading)
    ├── report.py         Markdown report renderer
    └── __main__.py       CLI: python -m app.ml run
└── smc/                  Phase 6: SMC market-structure engine, analysis only (docs/SMC.md, docs/SMC_RULES.md)
    ├── config.py         SMCConfig (all thresholds, validated, hashed id), ENGINE_VERSION smc@1.0.0
    ├── types.py          SMCObject / Transition: detection_ts, confirmation_ts, timestamped lifecycle
    ├── bars.py           validated arrays, contiguous segments, ATR + volume ratio from features/indicators.py
    ├── scan.py           forward-only lifecycle scans
    ├── swings.py         S1-S5 pivots, HH/HL/LH/LL, unconfirmed candidates
    ├── structure.py      B1-B5 BOS / CHoCH, trend
    ├── fvg.py            F1-F5 fair value gaps, partial / full mitigation
    ├── order_blocks.py   O1-O7 order blocks at breaks only, strength components
    ├── liquidity.py      L1-L6 BSL/SSL, EQH/EQL pools, sweep vs breakout
    ├── premium_discount.py P1-P4 dealing range, equilibrium, zones
    ├── engine.py         SMCEngine.analyze → SMCAnalysis.as_of(t) → SMCView
    ├── mtf.py            M1-M4 MultiTimeframeSMC: view_at, alignment_frame (align_context)
    ├── confluence.py     C1-C9 transparent confluence report (no orders, no signals)
    ├── chart.py          chart drawing objects (boxes, lines, markers)
    ├── verify.py         replay + future-perturbation non-repainting checks
    ├── service.py        SMCService: candles from MarketDataService, closed by as_of only
    └── __main__.py       CLI: python -m app.smc {report,stats,mtf,chart,verify}

legacy root modules       main.py, live_feed.py, ai/, strategy/, backtest/, paper/, gui/
                          (replaced progressively; see PROJECT_AUDIT.md §8)
                          ai/labels.py is now a re-export of app.ml.labels (one label map)
legacy/                   superseded files, kept for reference
scripts/bench_features.py feature pipeline benchmark
scripts/bench_smc.py      SMC engine benchmark
docs/FEATURES.md          feature schema documentation
docs/ML.md                ML protocol, written before the real-data run (sha256 stored in results)
docs/SMC.md, SMC_RULES.md SMC overview / exact detection rules
docs/reports/             evaluation reports (phase5_ml_*, phase6_smc_results.md/.json)
models/registry/          candidate models: metadata.json + index.json committed, *.joblib git-ignored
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
      ├─► live_feed.get_market_data → app.features.legacy (v0) → predictor (current model)
      └─► FeatureService (Phase 4) → sol_ta features → training / backtest / live / paper (Phases 5–9)
```

## 2b. Feature flow (Phase 4)

```
MarketDataService.get_candles(1h, 4h, 1d)          closed, validated candles
      │
      ▼
compute_features(candles, tf, schema)               per timeframe
      │  validate_candles (corrupt → error)
      │  split into contiguous segments at gaps
      │  indicators.py on each segment (vectorized, causal)
      │  warm-up rows per segment → NaN; inf → NaN
      ▼
align_context (4h, 1d → 1h rows)                    merge_asof on close times:
      │                                             ctx candle T usable iff T+ctx ≤ t+base;
      │                                             stale (missing) context → NaN
      ▼
build_feature_frame → schema.validate_columns       47 columns in schema order
      ├─► training_matrix   drop invalid rows (counted, never filled)
      └─► inference_row     latest closed candle only; any NaN → FeatureUnavailableError
```

Live inference (`FeatureService.latest`) recomputes only `min_history_bars`
(1h 923, 4h 252, 1d 252) — about 43 ms — and requires the row to be the most
recent closed 1h candle.

## 2c. ML flow (Phase 5)

```
FeatureService.build_dataset ─┐                       47 features per closed 1h candle t
MarketDataService 1h candles ─┤
                              ▼
make_labels (CostModel)               net trade return: buy open[t+1], sell close[t+6],
      │                               fee 0.10% + slippage 0.05% per side
      │                               BUY / SELL if net > 0, else HOLD; horizon gap → undefined
      ▼
build_ml_dataset                      valid features ∩ defined label, chronological, fingerprinted
      ▼
three_way_split 60/20/20              time-based purge: label_end < next block start
      │
      ├─ train ──► grid fit ──► validation: balanced accuracy → hyper-parameters
      │                         validation: net return → confidence threshold (≥ 30 trades)
      ├─ development (train+val) ──► 5 forward purged CV folds ──► eligibility rule
      │                              (val > 0, CV mean > 0, ≥ 3/5 folds profitable)
      ├─ test ──► refit on development, evaluated ONCE (+ baselines, bootstrap CI)
      └─ walk-forward ──► expanding window, retrain every 30 days, fixed settings
      ▼
ModelRegistry.register                models/registry/<algo>-vN-<UTC>/ status=candidate
      ▼
docs/reports/phase5_ml_evaluation.md  verdict: selected model OR "no proven edge"
```

No ML output reaches `main.py`, the strategy or the risk manager in Phase 5.
The legacy `ai/sol_model.joblib` stays in use by `main.py` until a replacement is
explicitly approved.

## 2d. SMC flow (Phase 6)

```
MarketDataService closed candles (one timeframe)      SMCService drops anything not closed by as_of
      ▼
prepare_bars          validate · segment at missing candles · ATR(14) / volume ratio per segment
      ▼
swings ─► structure (BOS/CHoCH) ─► order blocks (break + leg + displacement; FVG / sweep evidence)
fvgs · liquidity (levels, EQH/EQL pools, sweeps) · dealing ranges
      ▼
SMCAnalysis           objects with detection_ts / confirmation_ts + timestamped transitions
      ▼
as_of(t) → SMCView    only what was confirmed by t, statuses as of t
      ├─► MultiTimeframeSMC   view_at(t) on every timeframe; alignment_frame via align_context
      ├─► confluence_report   7 weighted factors with reasons + evidence; analysis_only, 0 orders
      └─► chart_objects       boxes / lines / markers for the dashboard (Phase 11-12)
```

Non-repainting is checked by replay (`analyse(candles[:j+1]).as_of(T) ==
analyse(all).as_of(T)`) and future perturbation, on synthetic and real data.
Nothing in `app/smc` is imported by `main.py`, the strategy, the risk manager
or `app/ml`.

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
| D9 | Warm-up = bars until the EMA/Wilder seed weight < 1e-4 | live (short window) and training (full history) agree within ~2e-4; costs 923 1h bars of history |
| D10 | Indicators restart at gaps (segment-wise) | an EMA bridging a hole mixes unrelated regimes; cost is a fresh warm-up after each gap |
| D11 | JSON schema generated from code, then authoritative + self-checking | one editable source (definitions.py), but runtime cannot silently diverge from the file |
| D12 | Context = 8 compact features per 4h/1d, prefixed `4h__`/`1d__` | EMA-200 on 1d would need 922 days; compact set needs 252 bars |
| D13 | Legacy 27-feature set kept as an adapter over indicators.py | keeps the existing model usable without retraining and without duplicate math |
| D14 | RSI with zero average loss = 100; flat price = NaN | mathematically defined value vs. genuinely undefined; never 0/50 by convention |
| D15 | Labels = exact net trade return under the same `CostModel` the evaluation uses (next-open entry, close t+6 exit, fee + slippage both legs) | a label can only say BUY/SELL if that trade would have made money after costs; HOLD means "costs eat the move" |
| D16 | Purging is time-based (`label_end < next block start`), not a fixed row count | exact for any horizon even when rows are missing (gaps, warm-up drops); a row-count purge (Phase 2 `ai/splits.py`) is only exact for contiguous candles, over-purges otherwise, and must be kept in sync with the horizon by hand |
| D17 | CV folds are forward-chaining only, so no embargo | an embargo protects training rows *after* a test fold; forward folds have none |
| D18 | Evaluation procedure pre-registered in `docs/ML.md` (sha256 stored with results); selection uses validation + CV only; test block evaluated once | prevents test-set tuning and selection bias; makes "no proven edge" a legitimate, reportable outcome |
| D19 | Class imbalance handled only via `class_weight` as a grid hyper-parameter (weights from training labels); no resampling | resampling breaks time order; validation decides whether weighting helps |
| D20 | Registry: `model.joblib` git-ignored, `metadata.json` / `index.json` committed; load verifies file sha256 and schema id; status always `candidate` | auditable history without binary bloat; tampered or schema-mismatched models fail loudly; promotion needs explicit approval |
| D21 | Phase 5 uses ~4 years of 1h history (from 2022-12-08) | 2 years give too few independent 6h trades for walk-forward and fewer market conditions. One Binance outage gap (2023-03-24) restarts features (D10), costing ~922 rows |
| D22 | ML trading evaluation is deliberately simple: fixed-horizon exit, no stops, one position, full equity, mark-to-market | judges the signal itself; stops/sizing belong to the risk engine (Phase 7) and backtester (Phase 8) and must not be tuned on the test block |
| D23 | Sharpe / Sortino from daily equity returns × √365 | crypto trades every day; hourly returns with mostly-flat exposure would inflate the ratios |
| D24 | Every SMC object has `detection_ts` (anchor open) and `confirmation_ts` (close of the confirming candle); later changes are `Transition`s stamped with the causing candle's close; views filter by time | non-repainting holds by construction and can be tested exactly: a prefix analysis must equal the full analysis as of the same time |
| D25 | Swings are fixed-width pivots (5/5, strict left, non-strict right), confirmed `swing_right` candles later; unconfirmed candidates are shown separately and used by no rule | a pivot cannot be known before its right-hand candles close; this is the usual repainting source in SMC indicators |
| D26 | Breaks use the candle close by default (wick optional); a swing stays the reference until a newer swing of its kind is confirmed; the first break is a BOS flagged `first_break` | a wick through a level is a sweep candidate, not a break (L3); a defined trend is needed before a CHoCH can exist |
| D27 | Order blocks exist only at BOS/CHoCH: the last opposite candle of the leg up to its extreme, with an ATR displacement filter; strength is a transparent weighted sum | prevents labelling every opposite-coloured candle as an OB; every component of the score is stored |
| D28 | A sweep and a breakout are decided by the first candle that trades beyond a level: close beyond = broken, wick ≥ 0.1 ATR beyond with the close back inside = swept | one rule, one candle: deterministic and known at that candle's close |
| D29 | No pattern spans a missing candle (segments); existing levels persist across gaps; ATR and volume ratio per segment, ATR NaN during warm-up → no FVG / OB / pool then | the 2023-03-24 outage must not create fake gaps or zones; the same gap policy as the feature pipeline (D10) |
| D30 | Multi-timeframe alignment reuses `align_context`; a missing HTF candle gives NaN, not a stale state; `view_at` and `alignment_frame` are cross-checked | one leak-free join for features and SMC; two independent implementations must agree |
| D31 | Confluence is a report, not a signal: hand-set weights, a reason and evidence per factor, `analysis_only`, `orders_created: 0` | the user's instruction; no SMC rule has a measured edge yet, so nothing may trade on it |
| D32 | Real-data regression (SOL/USDT 1h 2025 Q1) pins counts, a lifecycle digest and sampled prices; rule changes require an `ENGINE_VERSION` bump | silent behaviour changes in detection would otherwise go unnoticed |
| D33 | Phase 6 backfilled 5m and 15m (365 days) but did not refresh the 1h/4h/1d cache | `python -m app.ml run` uses the whole cache; new candles would change a re-run of the committed Phase 5 results |

## 4. Running

```bash
docker compose run --rm dev pytest                      # offline suite
docker compose run --rm dev pytest -m network           # live Binance checks
docker compose run --rm dev python -m app.data backfill --timeframe 1h 4h 1d --days 730
docker compose run --rm dev python -m app.data update --timeframe 1h
docker compose run --rm dev python -m app.data info --timeframe 1h
docker compose run --rm dev python -m app.features stats    # missing-value stats on cached history
docker compose run --rm dev python -m app.features latest   # live feature row (latest closed candle)
docker compose run --rm dev python -m app.features schema   # show schema id
docker compose run --rm dev python scripts/bench_features.py
docker compose run --rm dev python -m app.ml run        # Phase 5 experiment → docs/reports/, models/registry/
docker compose run --rm dev python -m app.smc stats --timeframe 5m 15m 1h 4h 1d   # SMC object counts
docker compose run --rm dev python -m app.smc report --base 1h --htf 4h 1d           # confluence report (analysis only)
docker compose run --rm dev python -m app.smc verify --timeframe 1h --cuts 50        # non-repainting check on real data
docker compose run --rm dev python scripts/bench_smc.py
docker compose run --rm dev python main.py              # hourly paper-only loop
```
