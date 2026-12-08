# Architecture

This document describes the current state and is updated each phase. For the original findings, see `PROJECT_AUDIT.md`. For the phase log, see `DEVELOPMENT_PROGRESS.md`.

**Safety invariants**
- Research and paper trading only. `Settings` raises an error if `LIVE_TRADING_ENABLED=true`.
- The platform uses public market-data endpoints only. No API key is passed to ccxt, and no code exists to place orders, read balances or make withdrawals.
- The risk kill switch (`app.risk`) starts DISABLED and has no live mode.
- Backtests and paper trading (`app.backtest`, `app.paper`) only simulate fills. Neither package imports ccxt or contains any order code; a test enforces this. Every signal passes the risk engine before it can become a simulated order.
- The database and the API (`app.db`, `app.api`, Phase 10) are opt-in and read-only towards the outside world. The API has GET routes only, and each request runs in a READ ONLY transaction. PostgreSQL publishes no port. The simulation core never imports the database layer; a test enforces this.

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
    ├── snapshot.py       Phase 7: DataSnapshot (close-time --end bound, fingerprints), read-only SnapshotMarketData
    └── __main__.py       CLI: python -m app.data {backfill,update,info,snapshot,verify-snapshot}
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
    ├── runner.py         Phase 7: snapshot-pinned runs, no-overwrite outputs, reproduce + deep compare
    └── __main__.py       CLI: python -m app.ml {run,dataset,reproduce}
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
└── signals/              Phase 7: signal engine, analysis only (docs/SIGNALS.md, docs/SIGNAL_RULES.md)
    ├── config.py         SignalConfig (all thresholds, validated, hashed id), ENGINE_VERSION signals@1.0.0
    ├── types.py          Signal (content hash, executable=False), SignalDecision, Gate, MLPrediction
    ├── rules.py          gates G2-G8: SMC, HTF, ML, technical, volatility, risk/reward, confidence
    ├── engine.py         SignalEngine.evaluate: G1 data checks, both directions, G9 duplicates
    ├── history.py        build_context (once per series), inputs_at, run_history, latest_decision
    ├── ml_source.py      RegistryMLSource, default-candidate rule, training-period guard
    ├── validation.py     SignalValidator V1-V8 (pre-risk checks)
    ├── interfaces.py     Phase 8 contract: RiskValidator protocol, RiskDecision, PaperOrderIntent
    ├── verify.py         replay + future-perturbation checks for decision series
    ├── service.py        SignalService: live cache or snapshot → decisions
    └── __main__.py       CLI: python -m app.signals {latest,history,verify}
└── risk/                 Phase 8: independent risk engine, paper only (docs/RISK.md, docs/RISK_CONFIG.md)
    ├── money.py          Decimal conversion (float repr, NaN/inf rejected), tick/step rounding
    ├── config.py         RiskConfig (research defaults, validated, hashed id), InstrumentSpec, Costs
    ├── sizing.py         net loss/gain per unit with fees + slippage; size_position
    ├── stops.py          ATR / swing / structure / order-block stops, validate_stop, tighten_stop (never widens)
    ├── targets.py        net R:R targets (1:1.5, 1:2, 1:3), validation, partial take-profits
    ├── portfolio.py      Position, PortfolioState: equity, exposure, open risk, consistency checks
    ├── monitors.py       RiskMonitor: drawdown, UTC daily loss, loss streak, cooldowns
    ├── killswitch.py     KillSwitch ENABLED / DISABLED (default) / HALTED, audit log, persistence
    ├── engine.py         RiskEngine (implements RiskValidator): checks R1-R9 → RiskDecision with reason codes
    ├── analytics.py      risk_report: dashboard JSON
    └── __main__.py       CLI: python -m app.risk {config,size,signals}
app/backtest/             Phase 9: event-driven backtesting (simulation only)
    ├── config.py         BacktestConfig: spot (default) / futures, costs = Phase 8, execution and margin options
    ├── events.py         15 event types; EventLog (append-only, refuses time going backwards)
    ├── execution.py      Candle; fill rules E1-E11 (next-candle fills, gaps, stop-first ambiguity, liquidity)
    ├── accounts.py       SpotAccount / FuturesAccount (separate), SimPosition, Fill, FuturesPortfolioState
    ├── simulation.py     Simulation.on_candle: signal → rules → RiskEngine → order → fills; state persistence
    ├── strategies.py     hold, buy_and_hold, ema_cross, ml_only, smc_only, ml_smc (signals only)
    ├── engine.py         run_backtest → BacktestResult (deterministic fingerprint)
    ├── metrics.py        returns, ratios, trade stats, bootstrap intervals, verdict rule
    ├── protocol.py       frozen protocol, sha256 lock (refuses the test period if changed)
    ├── runner.py         protocol plan on the pinned snapshot; real-data look-ahead check
    ├── report.py         tables, compact JSON, SVG equity charts
    └── __main__.py       CLI: python -m app.backtest {protocol,plan,verify,report}
app/paper/                Phase 9: paper trading on live public data (virtual portfolio, never an order)
    ├── store.py          PaperStore: SQLite, one transaction per candle, order_id primary key, writer lock
    ├── trader.py         PaperTrader (same Simulation as the backtester), LiveSignalProvider, kill-switch commands
    ├── monitor.py        status(): account, market, current signal, risk decision, positions, daily PnL, health
    ├── pg_store.py       Phase 10: PostgresPaperStore (same contract; opt-in with --store postgres)
    └── __main__.py       CLI: python -m app.paper {init,enable,disable,kill,resume,step,run,status,events,trades}
app/db/                   Phase 10: PostgreSQL (docs/DATABASE.md)
    ├── config.py         DATABASE_URL + pool settings from env; password always masked
    ├── session.py        pooled engine, session_scope (commit/rollback), READ ONLY sessions, ping
    ├── models.py         SQLAlchemy 2.x models (NUMERIC money, TIMESTAMPTZ, unique natural keys)
    ├── migrations/       Alembic (0001 initial schema); alembic.ini at the repo root
    ├── importers.py      Parquet candles, Phase 9 results JSON → tables (idempotent; conflicts refused)
    ├── timeutil.py       exact epoch-ms <-> UTC datetime
    └── __main__.py       CLI: python -m app.db {upgrade,downgrade,current,import-candles,import-backtests}
app/api/                  Phase 10: read-only FastAPI /api/v1 (docs/API.md)
    ├── main.py           create_app: middleware (request id, access log, security headers), CORS, routers
    ├── dependencies.py   READ ONLY session per request, pagination, time-range validation
    ├── errors.py         one error shape; no stack traces / SQL / credentials in responses
    ├── routers/          health, market_data, signals, portfolio, backtests, paper_trading (GET only)
    ├── schemas/          Pydantic response models (Decimal as exact JSON strings)
    └── services/queries.py  fixed, parameterised SELECTs with whitelisted filters

legacy root modules       main.py, live_feed.py, ai/, strategy/, backtest/, paper/, gui/
                          (replaced progressively; see PROJECT_AUDIT.md §8)
                          ai/labels.py is now a re-export of app.ml.labels (one label map)
legacy/                   superseded files, kept for reference
scripts/bench_features.py feature pipeline benchmark
scripts/bench_smc.py      SMC engine benchmark
scripts/bench_signals.py  signal engine benchmark (Phase 5 snapshot)
scripts/bench_risk.py     risk engine benchmark
scripts/bench_backtest.py backtest and paper-trading benchmark
data/snapshots/           committed snapshot manifests (phase5_ml.json pins the Phase 5 data)
docs/FEATURES.md          feature schema documentation
docs/ML.md                ML protocol, written before the real-data run (sha256 stored in results)
docs/SMC.md, SMC_RULES.md SMC overview / exact detection rules
docs/DATA_SNAPSHOTS.md    reproducible data snapshots
docs/SIGNALS.md, SIGNAL_RULES.md signal engine overview / exact decision rules
docs/RISK.md, RISK_CONFIG.md risk engine overview / every risk setting
docs/BACKTESTING.md, EXECUTION_MODEL.md, BACKTEST_PROTOCOL.md, PAPER_TRADING.md   Phase 9
docs/DATABASE.md, API.md, PHASE10_IMPLEMENTATION.md   Phase 10
alembic.ini               Alembic config (no URL inside; DATABASE_URL from the environment)
docs/reports/             evaluation reports (phase5_ml_*, phase6_smc_results.*, phase7_signals_results.*,
                          phase8_risk_results.*, phase9_backtest_protocol.json, phase9_backtest_results.*)
data/paper/               paper-trading accounts (SQLite, git-ignored)
models/registry/          candidate models: metadata.json + index.json committed, *.joblib git-ignored
tests/                    pytest; tests/network/* run only with -m network; tests/db/* only with -m postgres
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

## 2e. Snapshot and signal flow (Phase 7)

```
data/snapshots/<name>.json  end_ms (close-time bound), per-TF start + sha256, fingerprint
      ▼
SnapshotMarketData      verifies fingerprints · serves snapshot candles only · clock frozen at end_ms · read-only
      ├─► app.ml runner      dataset fingerprint · new run folder · reproduce = re-run + deep compare
      ▼
SignalService ─► build_context: SMC (1h/4h/1d) · features · ML probabilities (rounded to 12 dp)
      ▼
SignalEngine.evaluate    G1 data → per direction G2 SMC · G3 HTF · G4 ML · G5 technical · G6 volatility
                         · G7 stop/target/net R:R · G8 confidence → G9 duplicates → BUY | SELL | HOLD
      ▼
SignalValidator V1-V8 ─► RiskEngine (app.risk, Phase 8) ─► PaperOrderIntent (paper only; executor in Phase 9)
```

A decision at the close of candle t is a pure function of candles closed by t
and of passes in the previous 168 candles. Replay and future perturbation are
checked on synthetic and real data (`app/signals/verify.py`). Nothing in
`app/signals` is imported by `main.py`, the strategy or the legacy risk
manager. No component creates or sends orders.

## 2f. Risk flow (Phase 8)

```
Signal (data only) + PortfolioState + market price/time + kill switch + RiskMonitor
      ▼
RiskEngine.evaluate   R1 account consistent · R2 market data valid/fresh · R3 signal actionable, in time, near entry
                      · R4 drawdown / daily loss / streak / cooldown · R5 kill switch ENABLED · R6 positions
                      · R7 stop (validated, rounded away, never widened) · R8 target (net R:R)
                      · R9 size = min(risk %, open-risk, daily, drawdown rooms) / net loss per unit, capped by exposure
      ▼
RiskDecision          approved | reason codes, quantity, stop, target, plan (exact decimals), bound to signal id + hash
      ▼
PaperOrderIntent.from_approval   paper only (Phase 9 executes)        risk_report → dashboard JSON
```

Halts (fail closed): daily loss (released at the next UTC midnight), drawdown,
invalid market data, inconsistent portfolio, calculation errors, manual kill
(all others need a manual resume). The kill switch starts DISABLED and has no
live mode.

## 2g. Backtest and paper-trading flow (Phase 9)

```
backtest: pinned snapshot ─┐                              paper: public klines (cache refresh) ─┐
  strategy signals (causal,│precomputed)                    LiveSignalProvider (decision per close)│
                           ▼                                                                    ▼
        Simulation.on_candle(candle, signal)     ← one shared core →     PaperTrader.process → PaperStore (1 tx/candle)
          open:   pending orders fill (E1-E5) · funding · gap exits (E6, E8, E10)
          inside: stop / target / liquidation (E7-E10, stop first if both)
          close:  mark to market · risk monitor (halts) · time exits
                  signal → duplicate/conflict rules → RiskEngine.evaluate → PaperOrderIntent → pending order
                           ▼
        BacktestResult (trades, curve, events, fingerprint) → metrics + bootstrap → protocol verdict
```

## 2h. Persistence and API flow (Phase 10, opt-in)

```
Parquet cache, phase9 results JSON ──(python -m app.db import-*, read-only sources)──► PostgreSQL
PaperTrader ── PostgresPaperStore.commit_candle (ONE transaction: state, events, signal, decision, orders,
               order status, fills, trades, snapshot; FOR UPDATE on paper_state; advisory lock per account)
                                                                                    ──► PostgreSQL
FastAPI /api/v1 (GET only) ── READ ONLY transaction per request ── fixed parameterised SELECTs ◄── PostgreSQL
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
| D33 | Phase 6 backfilled 5m and 15m (365 days) but did not refresh the 1h/4h/1d cache | `python -m app.ml run` used the whole cache; new candles would change a re-run of the committed Phase 5 results. **Resolved in Phase 7** by D34–D36: Phase 5 is pinned by `data/snapshots/phase5_ml.json`, reproduced exactly, and the cache was then updated |
| D34 | Data snapshots: a close-time `end_ms` bound, a per-timeframe pinned start, a sha256 per timeframe, and explicit-UTC parsing only | a candle that was still forming at `end` must not enter; a later backfill must not change a pinned dataset; time-zone-dependent boundaries are rejected |
| D35 | Every `app.ml run` is pinned (the default end is the last cached close) and writes a new run folder; `--publish` refuses to overwrite; `reproduce` checks the dataset fingerprint before re-running | committed experiment results and model artifacts are never overwritten; a re-run is checkable number by number |
| D36 | `SnapshotMarketData` freezes the clock at `end_ms` and is read-only | the same services (features, SMC, signals) run on history exactly as they run live, with no way to download or leak newer data |
| D37 | Signal decision = a conjunction of independent gates; ML probabilities, SMC points, technical checks, HTF agreement and R:R are never averaged; confidence = count of strong families | the user's instruction; unrelated scales cannot be meaningfully averaged, and each rejection keeps a code and reason |
| D38 | ML lean `P(d)/(P(BUY)+P(SELL))`, default mode `veto`, in-sample candles unavailable | class-balanced models put ~40% on HOLD, so absolute thresholds removed every signal; Phase 5 found no edge, so the model may block but not create a setup; training-period predictions are not evidence |
| D39 | ML probabilities rounded to 12 decimals | `predict_proba` differs in the last bits with batch size and thread order; rounding makes a candle's decision independent of how much history was predicted |
| D40 | Duplicates are judged on passes in the previous 168 candles, not on emitted signals | a pure function of a fixed window, so a live decision that replays only the window equals the full-history decision exactly |
| D41 | The HTF confluence factor is weighted 0 inside the signal SMC score; HTF agreement is the separate G3 gate | the same evidence must not be counted twice |
| D42 | Phase 7 ships the risk contract (`RiskValidator` protocol, `PaperOrderIntent.from_approval`) but no implementation and no executor | a signal cannot become an order without independent risk approval; the risk engine is Phase 8 (now `app.risk`, D43–D49) |
| D43 | Risk math in `Decimal`; floats converted via their shortest repr; quantities floored to the step, stops rounded away from entry | money must be exact; rounding must never add risk |
| D44 | Risk per trade includes fees and slippage (entry, stop and target slippage separate; stop slippage 0.1% > entry 0.05%) | the stated maximum loss must be the real loss at the stop; stops are market exits into moving prices |
| D45 | The risk engine never imports signal-engine rules and re-validates the signal's levels with its own, stricter limits | the user's requirement of independence; some signals the signal engine passes are rejected here |
| D46 | Every account-limit check uses equity including unrealized PnL, and every new trade's budget is cut to the remaining open-risk, daily-loss and drawdown room | a trade must not be able to breach a limit if its stop is hit together with the existing positions' stops |
| D47 | Fail closed: invalid market data, inconsistent portfolio, time going backwards and any unexpected exception halt trading; only a daily-loss halt releases automatically | a risk engine that cannot compute must not approve anything |
| D48 | The kill switch starts DISABLED, has no live mode, logs every change, and a HALTED switch needs `resume` (operator + reason) | real-money trading is not supported; restarts must not silently re-enable trading |
| D49 | `RiskDecision` carries the risk engine's own levels and plan; `PaperOrderIntent` uses them and re-checks their sides | the order must reflect the risk-approved size and levels, not the raw signal |
| D50 | One event-driven `Simulation` core shared by the backtester and the paper trader; one candle per call | paper results must be reproducible by a backtest over the same candles (tested equal, including restarts) |
| D51 | Fills only at the next candle's open or later; stop first when stop and target share a candle; targets need a trade-through and never fill better than the target; gaps fill at the open | OHLC hides the intrabar path: never choose the favourable outcome |
| D52 | Simulator costs default to the Phase 8 risk config (stop slippage 0.1%) | the simulator must never fill more favourably than the risk engine assumed; a planned stop costs exactly -1R |
| D53 | Separate `SpotAccount` / `FuturesAccount`; spot is the default and long only (a SELL closes the long) | the brief forbids mixing spot and futures accounting |
| D54 | Futures: the risk engine sees free margin as the available balance (`FuturesPortfolioState`) but keeps its 1 x equity gross-exposure cap | constant funding drained the wallet below the notional of an open position and wrongly halted trading as "inconsistent"; leverage must not enlarge positions |
| D55 | Funding is a constant 0.01%/8 h charged to both sides; a liquidation loses the whole isolated margin | no historical funding data; conservative choices |
| D56 | The test period runs only under a locked protocol (sha256 of every assumption); ML strategies only on the test period | no tuning on test results; earlier periods are in-sample for the refit model |
| D57 | Verdict "positive expectancy" only with >= 30 trades, a bootstrap 95% interval of mean R above 0 and a positive net return | small samples must not be reported as profitable |
| D58 | Paper state in SQLite (one transaction per candle, `order_id` primary key, writer lock) until PostgreSQL | restarts must neither lose state nor execute an order twice |
| D59 | The paper kill switch starts DISABLED and is persisted; stops/targets are evaluated on closed 1h candles | an operator must enable paper trading; same decisions as the backtest (detected up to 1 h late) |
| D60 | PostgreSQL is opt-in; SQLite stays the default paper store; the simulation core has no database import | Phase 9 behaviour and results must not depend on the database (tested equal: SQLite = PostgreSQL = backtester) |
| D61 | Money in unconstrained NUMERIC (Decimal), time in TIMESTAMPTZ UTC, exact ms conversion | no float or fixed-scale rounding of balances, fees, fills or PnL |
| D62 | `order_id` / `position_id` / `fill_id` unique per account; `signal_id` unique globally (same id must carry the same content hash) | Phase 9 ids are deterministic per account (`ord:<signal_id>`); two accounts may see the same signal |
| D63 | Stop-loss / take-profit / liquidation fills have no order (`order_id` NULL, CHECKed) | Phase 9 triggers them from position levels, not from orders |
| D64 | `backtest_runs.run_id` is a UUID per execution; fingerprints and protocol hash are separate, non-unique columns; `import_key` makes re-imports no-ops | identical configurations can be run many times without losing history |
| D65 | API: GET routes only + READ ONLY transactions + loopback-only port + no stack traces | the API must not be able to change state or leak internals; production auth is future work |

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
docker compose run --rm dev python -m app.data snapshot --end 2026-12-07T18:00:00Z --name NAME --write   # pin data
docker compose run --rm dev python -m app.data verify-snapshot --manifest data/snapshots/phase5_ml.json
docker compose run --rm dev python -m app.ml run --end 2026-12-07T18:00:00Z   # pinned run → models/registry/experiments/<run_id>/
docker compose run --rm dev python -m app.ml reproduce --reference docs/reports/phase5_ml_results.json --snapshot data/snapshots/phase5_ml.json
docker compose run --rm dev python -m app.smc stats --timeframe 5m 15m 1h 4h 1d   # SMC object counts
docker compose run --rm dev python -m app.smc report --base 1h --htf 4h 1d           # confluence report (analysis only)
docker compose run --rm dev python -m app.smc verify --timeframe 1h --cuts 50        # non-repainting check on real data
docker compose run --rm dev python scripts/bench_smc.py
docker compose run --rm dev python -m app.signals latest --refresh                   # latest decision (analysis only)
docker compose run --rm dev python -m app.signals history --snapshot data/snapshots/phase5_ml.json --out /tmp/s.jsonl
docker compose run --rm dev python -m app.signals verify --snapshot data/snapshots/phase5_ml.json --bars 500 --cuts 12
docker compose run --rm dev python scripts/bench_signals.py
docker compose run --rm dev python -m app.risk config                                 # risk research defaults
docker compose run --rm dev python -m app.risk size --entry 150 --stop 146.5 --equity 10000
docker compose run --rm dev python -m app.risk signals --ml-mode veto                  # Phase 7 signals → risk engine
docker compose run --rm dev python scripts/bench_risk.py
docker compose run --rm dev python -m app.backtest protocol [--lock]                   # frozen Phase 9 protocol
docker compose run --rm dev python -m app.backtest plan --periods train,validation,test --out results.json
docker compose run --rm dev python -m app.backtest verify --cuts 3                    # look-ahead check, real data
docker compose run --rm dev python scripts/bench_backtest.py
docker compose run --rm dev python -m app.paper init --name demo                      # virtual account (kill switch DISABLED)
docker compose run --rm dev python -m app.paper enable --name demo --by OP --reason "paper session"
docker compose run --rm dev python -m app.paper run --name demo --interval 60         # live public data, simulated fills
docker compose run --rm dev python -m app.paper status --name demo --live-price
docker compose run --rm dev python main.py              # hourly paper-only loop
# Phase 10 (opt-in): PostgreSQL + read-only API
docker compose up -d db                                                                # not published to the host
docker compose run --rm dev python -m app.db upgrade                                  # migrations
docker compose run --rm dev python -m app.db import-candles --timeframes 1h,4h,1d
docker compose run --rm dev python -m app.db import-backtests --results docs/reports/phase9_backtest_results.json
docker compose run --rm dev python -m app.paper init --name demo --store postgres     # paper account in PostgreSQL
docker compose up -d api                                                               # http://127.0.0.1:8000/docs
docker compose run --rm dev pytest -m postgres                                         # temporary qp_test_* databases
```
