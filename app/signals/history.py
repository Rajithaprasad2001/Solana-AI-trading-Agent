"""Point-in-time inputs for every closed base candle, and the decision series.

``build_context`` runs each component once over the candles (SMC per timeframe,
the feature pipeline, the ML model on every valid row). ``inputs_at`` then
assembles what was known at one candle's close: SMC views ``as_of`` that close
(closed HTF candles only), that candle's feature row and ML probabilities.
Every component is causal, so evaluating candle i on the full history gives the
same result as evaluating it on the candles closed by its close (tested by
replay and future perturbation in ``app/signals/verify.py``).
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from app.data.snapshot import bound_candles
from app.data.timeframes import timeframe_to_ms
from app.features.pipeline import build_feature_frame
from app.features.schema import FeatureSchema, load_default_schema
from app.signals.engine import SignalEngine, SignalInputs
from app.signals.ml_source import PROB_COLUMNS, make_prediction
from app.signals.rules import REQUIRED_FEATURES, latest_closable_open
from app.signals.types import SignalDecision
from app.smc.config import SMCConfig
from app.smc.engine import SMCEngine
from app.smc.mtf import MultiTimeframeSMC


@dataclass
class SignalContext:
    symbol: str
    mtf: MultiTimeframeSMC
    schema: FeatureSchema
    features: dict[int, dict]                 # candle open ts -> required feature values
    ml_probs: dict[int, dict] | None          # candle open ts -> p_sell/p_hold/p_buy
    ml_card: dict | None
    as_of_ts: int | None
    provenance: dict = field(default_factory=dict)
    build_seconds: float = 0.0

    @property
    def base(self):
        return self.mtf.base


def required_timeframes(config, schema: FeatureSchema) -> list[str]:
    return list(dict.fromkeys([config.base_timeframe, *config.higher_timeframes, *schema.context_timeframes]))


def build_context(candles: dict[str, pd.DataFrame], symbol: str, engine: SignalEngine, *,
                  schema: FeatureSchema | None = None, smc_config: SMCConfig | None = None, ml_source=None,
                  as_of_ts: int | None = None, provenance: dict | None = None) -> SignalContext:
    """``candles``: closed candles per timeframe. With ``as_of_ts`` anything not closed by then is dropped."""
    t0 = time.perf_counter()
    cfg = engine.config
    schema = schema or load_default_schema()
    if schema.base_timeframe != cfg.base_timeframe:
        raise ValueError(f"feature schema base {schema.base_timeframe} != signal base {cfg.base_timeframe}")
    missing = [tf for tf in required_timeframes(cfg, schema) if tf not in candles]
    if missing:
        raise ValueError(f"candles missing for timeframes {missing}")
    if as_of_ts is not None:
        candles = {tf: bound_candles(df, tf, as_of_ts) for tf, df in candles.items()}
    smc = SMCEngine(smc_config)
    analyses = {tf: smc.analyze(candles[tf], symbol=symbol, timeframe=tf, now_ms=as_of_ts)
                for tf in [cfg.base_timeframe, *cfg.higher_timeframes]}
    mtf = MultiTimeframeSMC(cfg.base_timeframe, analyses)

    frame = build_feature_frame(candles[cfg.base_timeframe], schema,
                                {tf: candles[tf] for tf in schema.context_timeframes})
    ts = frame["timestamp"].to_numpy(dtype="int64")
    cols = {k: frame[k].to_numpy(dtype="float64") for k in REQUIRED_FEATURES}
    features = {int(t): {k: float(cols[k][i]) for k in REQUIRED_FEATURES} for i, t in enumerate(ts)}

    ml_probs, card = None, None
    if ml_source is not None and cfg.uses_ml:
        pf = ml_source.predict_frame(frame)
        arr = {c: pf[c].to_numpy(dtype="float64") for c in PROB_COLUMNS}
        ml_probs = {int(t): {c: float(arr[c][i]) for c in PROB_COLUMNS}
                    for i, t in enumerate(pf["timestamp"].to_numpy(dtype="int64"))}
        card = ml_source.info
    return SignalContext(symbol=symbol, mtf=mtf, schema=schema, features=features, ml_probs=ml_probs, ml_card=card,
                         as_of_ts=as_of_ts, provenance=dict(provenance or {}),
                         build_seconds=time.perf_counter() - t0)


def inputs_at(ctx: SignalContext, engine: SignalEngine, i: int) -> SignalInputs:
    cfg = engine.config
    bars = ctx.base.bars
    open_ts = int(bars.ts[i])
    as_of = bars.close_ts(i)
    views = ctx.mtf.view_at(as_of)
    ml, ml_issue = None, None
    if cfg.uses_ml:
        if ctx.ml_probs is None:
            ml_issue = "no ML source configured"
        elif open_ts not in ctx.ml_probs:
            ml_issue = "no ML prediction: model features invalid for this candle (warm-up/gap)"
        else:
            ml = make_prediction(ctx.ml_probs[open_ts], ctx.ml_card, open_ts)
    return SignalInputs(symbol=ctx.symbol, timeframe=cfg.base_timeframe, as_of_ts=as_of, candle_open_ts=open_ts,
                        base_view=views[cfg.base_timeframe],
                        htf_views={tf: views[tf] for tf in cfg.higher_timeframes},
                        features=ctx.features.get(open_ts), feature_schema_id=ctx.schema.id,
                        ml=ml, ml_issue=ml_issue, provenance=ctx.provenance)


def run_history(ctx: SignalContext, engine: SignalEngine, *, start_ms: int | None = None,
                end_ms: int | None = None) -> list[SignalDecision]:
    """One decision per base candle with open time in [start_ms, end_ms) (default: all)."""
    bars = ctx.base.bars
    ts = bars.ts
    lo = 0 if start_ms is None else int(np.searchsorted(ts, start_ms, side="left"))
    hi = bars.n if end_ms is None else int(np.searchsorted(ts, end_ms, side="left"))
    window = engine.config.dedupe_window_bars * engine.step
    recent: deque = deque()
    out = []
    for i in range(lo, hi):
        inp = inputs_at(ctx, engine, i)
        while recent and recent[0][0] < inp.as_of_ts - window:
            recent.popleft()
        decision = engine.evaluate(inp, recent)
        for d, anchor in decision.passed.items():
            recent.append((inp.as_of_ts, d, anchor))
        out.append(decision)
    return out


def latest_decision(ctx: SignalContext, engine: SignalEngine, now_ms: int) -> SignalDecision:
    """Decision for the latest candle closed by ``now_ms``; replays the dedupe window first (exact)."""
    cfg = engine.config
    expected = latest_closable_open(now_ms, cfg.base_timeframe)
    bars = ctx.base.bars
    if bars.n == 0 or int(bars.ts[-1]) != expected:
        from app.signals.types import SignalDecision as SD
        last = int(bars.ts[-1]) if bars.n else None
        return SD(ctx.symbol, cfg.base_timeframe, expected + timeframe_to_ms(cfg.base_timeframe), "unavailable", None,
                  [{"code": "missing_market_data",
                    "detail": f"latest closed {cfg.base_timeframe} candle {expected} is not cached (last: {last}); "
                              "update the cache"}], {})
    step = timeframe_to_ms(cfg.base_timeframe)
    # passes older than the window cannot affect the decision, so replaying the window is exact
    start = expected - cfg.dedupe_window_bars * step
    return run_history(ctx, engine, start_ms=start)[-1]


def decisions_frame(decisions: list[SignalDecision]) -> pd.DataFrame:
    """Compact table of a decision series (one row per candle)."""
    rows = []
    for d in decisions:
        s = d.signal
        rows.append({"as_of_ts": d.as_of_ts, "status": d.status, "direction": s.direction if s else None,
                     "entry": s.entry_reference if s else None, "stop_loss": s.stop_loss if s else None,
                     "take_profit": s.take_profit if s else None, "rr_net": s.risk_reward_net if s else None,
                     "confidence": (s.confidence or {}).get("level") if s else None,
                     "reason": (s.reasons[0]["code"] if s and s.reasons else (d.issues[0]["code"] if d.issues else None)),
                     "passed": ",".join(sorted(d.passed))})
    return pd.DataFrame(rows)
