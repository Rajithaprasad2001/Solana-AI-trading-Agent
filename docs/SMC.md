# Smart Money Concepts (SMC) engine

Phase 6 adds `app/smc/`: a deterministic market-structure engine that does not
repaint. It finds swings, BOS/CHoCH, fair value gaps, order blocks, liquidity
and premium/discount zones on any supported timeframe, and it can line several
timeframes up at a point in time.

> **Analysis only.** The engine creates no orders and no BUY/SELL signals. It is
> not connected to `main.py`, the strategy, the risk manager or the ML models.
> None of the SMC rules has been tested for profitability. Treat the output as a
> description of market structure, not as a trading edge.

The exact detection rules (S, B, F, O, L, P, M, C) are in
[SMC_RULES.md](SMC_RULES.md). Phase 6 results are in
[reports/phase6_smc_results.md](reports/phase6_smc_results.md).

## 1. Modules

| Module | Purpose |
|---|---|
| `config.py` | `SMCConfig`: every threshold, validated, with a hashed `id`; `ENGINE_VERSION` |
| `types.py` | `SMCObject`, `Transition`, statuses, deterministic ids |
| `bars.py` | candle validation (`app.data.validation`), contiguous segments, ATR and volume ratio from `app.features.indicators` (no indicator is re-implemented) |
| `scan.py` | forward-only scans used to build lifecycles (first hit, running penetration) |
| `swings.py` | S1–S5: pivots, HH/HL/LH/LL, tentative candidates |
| `structure.py` | B1–B5: BOS / CHoCH, trend |
| `fvg.py` | F1–F5: fair value gaps, partial and full mitigation |
| `order_blocks.py` | O1–O7: order blocks at structure breaks, strength score |
| `liquidity.py` | L1–L6: BSL/SSL levels, EQH/EQL pools, sweep vs breakout |
| `premium_discount.py` | P1–P4: dealing range, equilibrium, premium/discount |
| `engine.py` | `SMCEngine.analyze` → `SMCAnalysis` → point-in-time `SMCView` |
| `mtf.py` | M1–M4: `MultiTimeframeSMC`, per-candle state, HTF alignment |
| `confluence.py` | C1–C9: transparent confluence report (no orders) |
| `chart.py` | chart drawing objects (boxes, lines, markers) |
| `verify.py` | replay and future-perturbation checks on any candle series |
| `service.py` | `SMCService`: reads candles from `MarketDataService` |
| `__main__.py` | CLI: `python -m app.smc {report,stats,mtf,chart,verify}` |

## 2. Flow

```
MarketDataService (closed, validated candles)            one timeframe at a time
      ▼
prepare_bars      validate · segments at missing candles · ATR(14) and volume ratio per segment
      ▼
detect_swings ─► detect_structure ─┐
detect_fvgs ───────────────────────┤
detect_liquidity (levels, pools, sweeps) ─► detect_order_blocks (break + leg + FVG/sweep evidence)
detect_dealing_ranges ─────────────┘
      ▼
SMCAnalysis       every object: detection_ts, confirmation_ts, timestamped transitions
      ▼
as_of(t) ─► SMCView      only objects confirmed by t, statuses as of t, trend, range, zone
      │
      ├─► MultiTimeframeSMC.view_at(t)   same t on every timeframe (HTF: closed candles only)
      ├─► confluence_report(view, htf_views)   factors + reasons, analysis only
      └─► chart_objects(view)            drawing objects for the dashboard
```

## 3. Objects

Every detected object is an `SMCObject`:

| Field | Meaning |
|---|---|
| `id` | deterministic, built from symbol, timeframe, type and candle timestamps (for example `SOLUSDT:1h:fvg:bullish:1735869600000`) |
| `type` | `swing_high`, `swing_low`, `bos`, `choch`, `fvg`, `order_block`, `liquidity_level`, `liquidity_pool`, `liquidity_sweep`, `dealing_range` |
| `symbol`, `timeframe` | for example `SOL/USDT`, `1h` |
| `direction` | `bullish`, `bearish` or `neutral` |
| `label` | `HH`/`HL`/`LH`/`LL`, `BOS`/`CHoCH`, `Bullish FVG`, `Bullish OB`, `BSL`/`SSL`, `EQH`/`EQL`, `BSL sweep`/`SSL sweep` |
| `detection_ts` | open time of the anchor candle (UTC ms) |
| `confirmation_ts` | close time of the confirming candle: the first moment the object may be used |
| `upper`, `lower`, `midpoint` | zone bounds. For levels `upper == lower`, and `to_dict()` also gives `price_level` |
| `transitions` | `[(ts, status, value)]`: mitigation %, swept, broken, invalidated, expired, superseded |
| `meta` | rule inputs and evidence (for example `strength_components`, `members`, `confirmation_delay_bars`) |

`obj.status_at(t)`, `obj.value_at(t)` (mitigation %), `obj.valid_at(t)` and
`obj.to_dict(t)` give an object's state at any time `t`.

## 4. Python usage

```python
from app.smc import SMCEngine, SMCConfig, MultiTimeframeSMC, confluence_report, chart_objects

engine = SMCEngine(SMCConfig())                       # defaults: docs/SMC_RULES.md
a1h = engine.analyze(candles_1h, symbol="SOL/USDT", timeframe="1h")
view = a1h.as_of(t)                                   # exactly what was knowable at time t (UTC ms)
view.trend, view.last_break, view.dealing_range, view.zone
view.active("order_blocks")                           # valid OBs at t
snap = a1h.snapshot()                                 # latest view + unconfirmed swing candidates

mtf = MultiTimeframeSMC("1h", {"1h": a1h, "4h": a4h, "1d": a1d})
views = mtf.view_at(t)                                # every timeframe as of t (closed HTF candles only)
mtf.alignment_frame()                                 # one row per 1h candle with 4h/1d state (align_context)
report = confluence_report(views["1h"], {"4h": views["4h"], "1d": views["1d"]})
shapes = chart_objects(snap, since_ts=t0)
```

`SMCService(MarketDataService)` does the same from the candle cache. It always
drops candles that have not closed by `as_of` (default: now) on every timeframe.

## 5. CLI

```bash
docker compose run --rm dev python -m app.smc stats  --timeframe 5m 15m 1h 4h 1d
docker compose run --rm dev python -m app.smc report --base 1h --htf 4h 1d          # latest closed 1h candle
docker compose run --rm dev python -m app.smc report --base 1h --htf 4h 1d --as-of 2025-03-01T12:00Z
docker compose run --rm dev python -m app.smc mtf    --base 15m --htf 1h 4h 1d     # trend agreement statistics
docker compose run --rm dev python -m app.smc chart  --timeframe 1h --since 2026-11-01 --active-only
docker compose run --rm dev python -m app.smc verify --timeframe 1h 4h --cuts 50   # replay + perturbation on real data
docker compose run --rm dev python scripts/bench_smc.py
```

The commands read the local cache, which you fill with
`python -m app.data backfill --timeframe 5m 15m 1h 4h 1d`. Add `--refresh` to
update the cache from Binance public endpoints first. With no flag, nothing is
downloaded.

## 6. Multi-timeframe

- Each timeframe is analysed on its own candles (M1).
- `view_at(t)` gives every timeframe as of `t`. A higher-timeframe candle that
  has not closed by `t` is never used (M2).
- `alignment_frame()` attaches the higher-timeframe state (trend, last break,
  dealing range) to every base candle with `align_context`, the same leak-free
  join the feature pipeline uses (M3). If a higher-timeframe candle is missing,
  the state is NaN, never a stale value.
- `alignment_summary()` reports how often the trends agree and how many base
  BOS/CHoCH events point in the higher-timeframe trend's direction. These are
  descriptive statistics, not a performance measure.

## 7. Confluence report

`confluence_report(view, htf_views, ConfluenceConfig())` returns:

- `factors`: seven factors (structure, break, fvg, order_block, liquidity_sweep,
  premium_discount, htf_alignment). Each has `weight`, `bullish_points`,
  `bearish_points`, `direction`, a `reason` in words and the `evidence` objects.
- `bullish_score`, `bearish_score`, `net_score` and `context_bias`
  (bullish/bearish/neutral, with the rule written out).
- `analysis_only: true`, `orders_created: 0` and a disclaimer.

The weights (20/15/10/15/15/10/15) are hand-set defaults chosen for readability.
They have not been tuned or validated. Phase 7 must not treat the score as a
signal without its own pre-registered evaluation.

## 8. Chart objects

`chart_objects(view)` returns JSON-ready dicts:
`id, type, direction, timeframe, start_ts, end_ts, upper, lower, midpoint, status, label, shape, metadata`.

| type | shape | drawn from → to |
|---|---|---|
| `swing` | marker | pivot candle; the label is HH/HL/LH/LL (H/L for the first swing). Unconfirmed candidates have `status="unconfirmed"`, labels `H?`/`L?` and `metadata.confirmed=false` |
| `bos`, `choch` | line | swing candle → break candle, at the swing price |
| `fvg`, `order_block` | box | anchor candle → the end of the object, or `as_of` if it is alive (`metadata.extends_right`) |
| `liquidity_level`, `liquidity_pool` | line | swing (first member) → swept/broken/expired, or `as_of` |
| `liquidity_sweep` | marker | sweep candle; spans the swept level and the wick extreme |
| `premium_zone`, `discount_zone`, `equilibrium` | box, box, line | the earlier swing of the current dealing range → `as_of` |

`metadata` also carries `confirmation_ts`, so a chart can show when each object
became known.

## 9. Non-repainting guarantee

1. Every object is created at the close of the candle that confirms it, and
   every later change is stamped with the close time of the candle that caused
   it.
2. `as_of(t)` uses only `confirmation_ts <= t` and transitions `<= t`.
3. Pivots need `swing_right` closed candles after them. Candidates that are not
   yet confirmed are reported only as `unconfirmed` and never feed another rule.
4. Higher-timeframe data is used only after its candle closes (M2 and M3).

How this is tested (`tests/smc/test_non_repainting.py`, `test_mtf.py`,
`app/smc/verify.py`):

| Check | What it proves |
|---|---|
| **replay** at every cut, on random walks with gaps (3 configurations) and on every scenario | analysing only the candles closed by T gives exactly the full analysis viewed as of T: every object, status, transition, %, trend, zone and tentative swing |
| **future perturbation** (60 random cuts plus the last one, × 3 configurations) | changing every candle after T does not change anything known at T |
| **leaky engines** | the harness does detect repainting: a pivot "confirmed" on its own candle, and an ATR shifted one candle into the future, both cause mismatches |
| **HTF** | an HTF view at t uses only HTF candles closed by t; changing the still-open HTF candle changes nothing; `alignment_frame` agrees with `view_at` |
| **real data** | `python -m app.smc verify` runs replay and perturbation on cached SOL/USDT candles for every timeframe (results in the Phase 6 report) |

## 10. Known limitations

- **No edge claimed.** The rules follow common SMC definitions, made exact. None
  of them, including the order-block strength and the confluence weights, has
  been evaluated for profitability. That requires the Phase 8 backtester and a
  pre-registered protocol, as in Phase 5.
- **Confirmation lag is real.** Swings appear 5 candles late (default), and an
  order block is known only when its break closes. Live use sees the same delays
  as the tests.
- **The window start matters.** Results depend on the first analysed candle:
  ATR needs a 41-candle warm-up, and the first break is labelled BOS by
  definition. Results never change when newer candles arrive. Analysing a
  different starting window, such as `--limit`, can still label the early part
  differently. Use the full cache for reproducible studies.
- **Simplifications.** Swings are fixed-width pivots (no internal/external
  structure hierarchy). Liquidity levels come from swings only (no session or
  daily highs/lows). Order blocks have no breaker or mitigation-block variants.
  Equal highs/lows use a fixed ATR tolerance. A sweep is decided by the first
  candle that trades beyond a level, and the level then stays `swept`. A later
  close beyond it is reported by the structure as a BOS/CHoCH (see the L3 note
  in the rules).
- **The 1h/4h/1d cache was not updated in Phase 6.** `python -m app.ml run` uses
  the whole cache, so new 1h/4h/1d candles would change a re-run of the Phase 5
  experiment. The 5m and 15m caches (365 days) are new in this phase, and they
  run later than the 1h/4h/1d data. Base rows near the end may therefore show
  "unknown" higher-timeframe state.
