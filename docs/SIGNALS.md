# Signal engine (Phase 7)

`app/signals/` turns evidence that is known at the close of a 1h candle into
one **decision**:
- **BUY**, **SELL** or **HOLD**, each a full audit record;
- or **unavailable** (no signal at all) when required data is missing or
  invalid.

The evidence comes from SMC structure, a research ML model, technical
features, higher timeframes, volatility and structure-based risk/reward.

> **Signals are not orders.** A `Signal` has no quantity and
> `executable=False`, and nothing in `app/signals` talks to an exchange. A
> signal reaches paper execution only through independent risk validation
> (Phase 8, §6).
>
> **No edge is claimed.** Phase 5 found no proven ML edge, and the SMC rules
> (Phase 6) were never evaluated for profitability. Phase 7 reports how often
> signals occur, never how they performed. Performance is for the Phase 8
> backtester under a pre-registered protocol.

The exact rules are in [SIGNAL_RULES.md](SIGNAL_RULES.md). Data pinning is in
[DATA_SNAPSHOTS.md](DATA_SNAPSHOTS.md). The results are in
[reports/phase7_signals_results.md](reports/phase7_signals_results.md).

## 1. Modules

| Module | Purpose |
|---|---|
| `config.py` | `SignalConfig`: every threshold, validated, hashed `id`; `ENGINE_VERSION signals@1.0.0` |
| `types.py` | `Signal` (with content hash), `SignalDecision`, `Gate`, `MLPrediction` |
| `rules.py` | gates G2–G8: SMC, HTF, ML, technical, volatility, risk/reward, confidence |
| `engine.py` | `SignalEngine.evaluate(inputs, recent_passes)`: G1 data checks, both directions, G9 dedupe, signal record |
| `history.py` | `build_context` (each component computed once), `inputs_at`, `run_history`, `latest_decision` |
| `ml_source.py` | `RegistryMLSource` (hash- and schema-checked registry load), default-candidate rule, training-period guard |
| `validation.py` | `SignalValidator` V1–V8: structure, expiry, drift, duplicates (pre-risk) |
| `interfaces.py` | Phase 8 contract: `RiskValidator` protocol, `RiskDecision`, `AccountState`, `PaperOrderIntent.from_approval` |
| `verify.py` | replay and future-perturbation checks for decision series |
| `service.py` | `SignalService`: data (live cache or read-only snapshot) → decisions |
| `__main__.py` | CLI `python -m app.signals {latest,history,verify}` |

## 2. Flow

```
MarketDataService / SnapshotMarketData          service clock = now (live) or snapshot end
      │  closed 1h / 4h / 1d candles only
      ├─► SMCEngine per timeframe ─► MultiTimeframeSMC ─► views as_of(close of t)   (app/smc, Phase 6)
      ├─► build_feature_frame (sol_ta) ─► feature row of t                         (app/features, Phase 4)
      └─► RegistryMLSource.predict_frame ─► P(SELL/HOLD/BUY) of t                  (app/ml registry, Phase 5)
                         ▼
SignalEngine.evaluate   G1 data → for BUY and SELL: G2 SMC · G3 HTF · G4 ML · G5 technical ·
                        G6 volatility · G7 stop/target/R:R · G8 confidence → G9 duplicates
                         ▼
SignalDecision          status evaluated | unavailable;  Signal BUY | SELL | HOLD (full record)
                         ▼
SignalValidator (V1–V8) ─► RiskValidator (Phase 8) ─► PaperOrderIntent (paper only, Phase 9)
```

**Separate scores, never averaged.**
- SMC confluence points (`app.smc.confluence`), the ML probabilities/lean,
  technical confirmations, HTF agreement and R:R are each judged against their
  own thresholds.
- The decision is a conjunction of gates.
- `confidence` counts how many independent families are strong. It is not a
  probability.

## 3. A signal record

| Field | Content |
|---|---|
| `signal_id`, `content_hash` | deterministic id `sig:SOLUSDT:1h:BUY:<signal_ts>:<config_id>`; sha256 of the content |
| `symbol`, `timeframe`, `direction` | `SOL/USDT`, `1h`, `BUY`/`SELL`/`HOLD` |
| `signal_ts`, `candle_open_ts`, `valid_until_ts` | close of the decision candle (UTC ms + ISO); expiry |
| `entry_reference`, `stop_loss`, `take_profit` | last close; protective swing ± 0.25 ATR; nearest opposing liquidity |
| `risk_reward`, `risk_reward_net` | gross, and after fees + slippage (`CostModel`) |
| `confidence` | level, score, per-family values and rules, `calibrated: false` |
| `evidence` | SMC factors with object ids, HTF, ML, technical checks, volatility, risk |
| `invalidation` | stop, structure break, expiry, entry drift, target taken, HTF turn |
| `model` | model id, version, algorithm, `status: candidate`, `research_only`, probabilities, lean, out-of-sample flag, mode |
| `feature_schema_id` | e.g. `sol_ta@1.0.0#3eaf836965d6` |
| `smc_context` | trend, last BOS/CHoCH, zone, all confluence factors with reasons, SMC engine/config |
| `htf_confirmation` | per HTF: trend, aligned, last closed candle, last break; gate result |
| `technical`, `volatility` | each check with values; volatility regime |
| `setup` | setup key (direction + anchoring break), protective swing, target, triggers |
| `inputs` | last closed candle per timeframe, data source, snapshot id/fingerprint |
| `reasons`, `rejected` | HOLD: every failed gate of both directions, with codes |
| `engine_version`, `config_id`, `executable=false`, `disclaimer` | |

## 4. Usage

```python
from app.data.service import build_default_service
from app.data.snapshot import SnapshotMarketData, load_snapshot
from app.signals import SignalConfig
from app.signals.service import SignalService

live = SignalService(build_default_service())                       # default rules, ML veto
decision = live.latest("SOL/USDT", refresh=True)                     # latest closed 1h candle
decision.signal.to_dict() if decision.signal else decision.issues

hist = SignalService(SnapshotMarketData(build_default_service(), load_snapshot("data/snapshots/phase5_ml.json")),
                     SignalConfig(ml_mode="off"))
decisions = hist.history("SOL/USDT")                                 # one per candle, as known at its close
```

```bash
docker compose run --rm dev python -m app.signals latest --refresh            # live (Binance public data)
docker compose run --rm dev python -m app.signals history --snapshot data/snapshots/phase5_ml.json \
       --start 2026-03-06T16:00:00Z --out /tmp/signals.jsonl                   # pinned history
docker compose run --rm dev python -m app.signals verify --end 2026-12-07T18:00:00Z --bars 500 --cuts 12
docker compose run --rm dev python scripts/bench_signals.py
```

Options:
- `--ml-mode off|veto|confirm|signal` selects the ML mode.
- `--ml-model <model_id>` overrides the default-candidate rule.
- With ML on, decisions inside the model's training period are `unavailable`
  (`ml_in_sample`). For the current candidates, history with ML starts at
  2026-03-06 16:00 UTC (the Phase 5 test block).

## 5. Non-repainting

Every decision is a pure function of data closed by its `signal_ts`:
- SMC views come from `as_of`;
- features and ML probabilities are per row;
- HTF data counts only from closed candles;
- the duplicate rule uses passes from the previous 168 candles only.

`app/signals/verify.py` checks this in two ways:
- **Replay:** rebuilding everything from candles closed by T gives identical
  decisions up to T.
- **Perturbation:** replacing every candle not closed by T on every timeframe
  (including a still-forming HTF candle) changes no decision up to T.

The decisions are compared as complete records, including the content hash.
The tests also confirm that the harness catches a deliberately leaky model.

## 6. Phase 8 risk contract (`app/signals/interfaces.py`)

```
Signal ─► SignalValidator.check(signal, now_ms, current_price, accepted_setups)
       ─► RiskEngine.evaluate(signal, account=PortfolioState, now_ms, market_price, market_ts) -> RiskDecision   (app.risk, Phase 8)
       ─► PaperOrderIntent.from_approval(signal, decision, now_ms, market_price)                     (paper only)
```

`PaperOrderIntent.from_approval` raises `ExecutionBlocked` in each of these
cases:
- the decision is not an approved `RiskDecision`;
- it was made for a different or edited signal (id and content hash);
- it has no positive quantity, or it is dated in the future;
- the signal fails `SignalValidator` at that moment (for example, it has
  expired or drifted).

The size, stop and target always come from the risk decision. Phase 8 added
the implementation, `app.risk.RiskEngine` (see [RISK.md](RISK.md)). There is
still no executor (Phase 9). The legacy `strategy/risk_manager.py` and
`main.py` are unchanged and are not connected to this engine.

## 7. Known limitations

- **No validated edge.** The signal frequencies in the Phase 7 report describe
  activity only. Thresholds are a priori. The ML threshold was changed once,
  after looking at probability distributions only (SIGNAL_RULES.md G4).
- **ML coverage is short.** The current candidates were trained on data up to
  2026-03-06, so ML-based history covers only about 9 months (36 signals with
  the defaults). Before that, use `--ml-mode off`.
- **Base-timeframe levels only.** Stops and targets come from 1h swings and 1h
  liquidity. HTF levels, sessions and order-book data are not used.
- **Entry is a reference.** It is the decision candle's close. Fills,
  slippage beyond the cost model, partial fills and position management are for
  Phases 8–9.
- **One position per setup** is not enforced here. Deduplication is per setup
  key, and exposure limits are the risk engine's job (Phase 8).
- **Speed.** A full 4-year history (35,039 candles, ML off) takes about
  2 minutes (about 290 decisions/s, dominated by SMC views). A live decision
  replays the 168-candle window and takes about 1 s.
