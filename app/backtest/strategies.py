"""Strategies compared by the backtester. Each one only produces Signals; every Signal then goes
through the same risk engine and execution model (except the two passive benchmarks).

    hold          always HOLD: no signal, no trade (baseline)
    buy_and_hold  passive benchmark: all cash into SOL at the first open, sold at the end (no risk engine)
    ema_cross     EMA20/EMA50 cross (feature ``ema_spread_20_50`` changes sign), stop 2 ATR, target net 2R
    ml_only       registered research-candidate model alone: predicted BUY/SELL with probability >= the
                  model's own threshold; stop 2 ATR, target net 2R, exit after the label horizon (6 bars)
    smc_only      Phase 7 signal engine, ML off
    ml_smc        Phase 7 signal engine, ML veto (the default configuration)

All parameters are fixed a priori (docs/BACKTEST_PROTOCOL.md); none was tuned
on any backtest result. Signals are precomputed by causal components (features,
SMC, ML, signal engine: each verified non-repainting in Phases 4-7); the
simulation asks for the signal of a candle only at that candle's close.
"""

from __future__ import annotations

import hashlib
import json
import math

import numpy as np
import pandas as pd

from app.data.timeframes import timeframe_to_ms
from app.features.pipeline import build_feature_frame
from app.features.schema import FeatureSchema
from app.ml.labels import BUY as ML_BUY, CLASSES, SELL as ML_SELL
from app.risk.config import Costs, InstrumentSpec, RiskConfig
from app.risk.money import D
from app.risk.targets import net_rr, rr_target_price
from app.signals.types import BUY, SELL, Signal

STRATEGIES = ("hold", "buy_and_hold", "ema_cross", "ml_only", "smc_only", "ml_smc")
BASELINE_VERSION = "baseline@1.0.0"

EMA_PARAMS = {"feature": "ema_spread_20_50", "rule": "sign change of EMA20/EMA50 - 1 between consecutive closes",
              "stop_atr": 2.0, "target_net_rr": 2.0, "expiry_bars": 3}
ML_ONLY_PARAMS = {"rule": "argmax class is BUY/SELL and its probability >= the model's confidence_threshold; "
                          "out-of-sample candles only",
                  "stop_atr": 2.0, "target_net_rr": 2.0, "expiry_bars": 3, "exit_after_label_horizon": True}


def _hash(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:12]


class Strategy:
    """Signals keyed by decision-candle close time."""
    name = "strategy"
    passive = False
    uses_ml = False
    max_holding_bars: int | None = None

    def __init__(self, signals: dict | None = None, *, info: dict | None = None) -> None:
        self.signals = dict(signals or {})
        self.info = dict(info or {})

    def signal_at(self, close_ts: int):
        return self.signals.get(int(close_ts))

    def describe(self) -> dict:
        actionable = [x for x in self.signals.values() if x is not None and x.direction in (BUY, SELL)]
        return {"name": self.name, "passive": self.passive, "uses_ml": self.uses_ml,
                "max_holding_bars": self.max_holding_bars, "actionable_signals": len(actionable), **self.info}


class HoldStrategy(Strategy):
    name = "hold"

    def __init__(self) -> None:
        super().__init__(info={"rule": "never trades"})


class BuyAndHold(Strategy):
    name = "buy_and_hold"
    passive = True

    def __init__(self) -> None:
        super().__init__(info={"rule": "spend all cash on SOL at the first open (fee + slippage), mark to market, "
                                       "sell at the last close; NOT risk-managed (benchmark only)"})


class SignalEngineStrategy(Strategy):
    """Phase 7 signal engine decisions (every decision candle, HOLD included)."""

    def __init__(self, name: str, decisions, *, info: dict) -> None:
        super().__init__({d.as_of_ts: d.signal for d in decisions}, info=info)
        self.name = name
        self.uses_ml = info.get("ml_mode", "off") != "off"


def baseline_signal(*, strategy: str, config_id: str, side: str, symbol: str, timeframe: str, open_ts: int,
                    close: float, atr: float, stop_atr: float, target_rr: float, expiry_bars: int,
                    schema_id: str, costs: Costs, spec: InstrumentSpec, model: dict | None = None,
                    evidence: list | None = None) -> Signal | None:
    """A BUY/SELL Signal with an ATR stop and a net R:R target (same cost model as the risk engine)."""
    if not (math.isfinite(close) and math.isfinite(atr) and close > 0 and atr > 0):
        return None
    step = timeframe_to_ms(timeframe)
    close_ts = int(open_ts) + step
    stop = close - stop_atr * atr if side == BUY else close + stop_atr * atr
    if stop <= 0:
        return None
    tp = float(rr_target_price(side, close, stop, target_rr, costs, spec.tick_size))
    rr = abs(tp - close) / abs(close - stop)
    rr_net = float(round(net_rr(side, D(close), D(stop), D(tp), costs), 6))
    return Signal(
        signal_id=f"sig:{symbol.replace('/', '')}:{timeframe}:{side}:{close_ts}:{config_id}", symbol=symbol,
        timeframe=timeframe, direction=side, signal_ts=close_ts, candle_open_ts=int(open_ts),
        valid_until_ts=close_ts + expiry_bars * step, entry_reference=float(close), stop_loss=float(stop),
        take_profit=tp, risk_reward=rr, risk_reward_net=rr_net,
        confidence={"level": None, "note": f"{strategy} baseline: no confidence model"},
        evidence=evidence or [], invalidation=[{"type": "stop_loss", "price": float(stop)}],
        reasons=[{"code": "baseline_rule", "detail": strategy}], model=model, feature_schema_id=schema_id,
        smc_context={"atr": float(atr)}, htf_confirmation={}, technical={}, volatility={},
        setup={"key": f"{side}:{close_ts}"}, inputs={"decision_candle_open_ts": int(open_ts)},
        engine_version=f"{BASELINE_VERSION}/{strategy}", config_id=config_id)


def feature_frame(candles: dict[str, pd.DataFrame], schema: FeatureSchema) -> pd.DataFrame:
    return build_feature_frame(candles[schema.base_timeframe], schema,
                               {tf: candles[tf] for tf in schema.context_timeframes})


def _atr_close(frame: pd.DataFrame, candles_1h: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    close = candles_1h.set_index("timestamp")["close"].reindex(frame["timestamp"]).to_numpy(dtype="float64")
    atr = frame["atr_pct_14"].to_numpy(dtype="float64") * close
    return frame["timestamp"].to_numpy(dtype="int64"), close, atr


def ema_cross_strategy(frame: pd.DataFrame, candles_1h: pd.DataFrame, schema: FeatureSchema, *,
                       symbol: str = "SOL/USDT", risk_config: RiskConfig | None = None,
                       spec: InstrumentSpec | None = None) -> Strategy:
    rc, spec = risk_config or RiskConfig(), spec or InstrumentSpec()
    costs = Costs.from_config(rc)
    p = EMA_PARAMS
    cid = _hash({"strategy": "ema_cross", **p, "schema": schema.id, "costs": costs.to_dict()})
    ts, close, atr = _atr_close(frame, candles_1h)
    spread = frame[p["feature"]].to_numpy(dtype="float64")
    sigs = {}
    for i in range(1, len(ts)):
        a, b = spread[i - 1], spread[i]
        if not (math.isfinite(a) and math.isfinite(b)) or ts[i] - ts[i - 1] != timeframe_to_ms(schema.base_timeframe):
            continue
        side = BUY if a <= 0 < b else SELL if a >= 0 > b else None
        if side:
            sig = baseline_signal(strategy="ema_cross", config_id=cid, side=side, symbol=symbol,
                                  timeframe=schema.base_timeframe, open_ts=int(ts[i]), close=close[i], atr=atr[i],
                                  stop_atr=p["stop_atr"], target_rr=p["target_net_rr"], expiry_bars=p["expiry_bars"],
                                  schema_id=schema.id, costs=costs, spec=spec,
                                  evidence=[{"source": "technical", "name": p["feature"], "value": float(b)}])
            if sig:
                sigs[sig.signal_ts] = sig
    s = Strategy(sigs, info={"config_id": cid, "params": p, "feature_schema_id": schema.id})
    s.name = "ema_cross"
    return s


def ml_only_strategy(frame: pd.DataFrame, candles_1h: pd.DataFrame, schema: FeatureSchema, ml_source,
                     label_horizon: int, *, symbol: str = "SOL/USDT", risk_config: RiskConfig | None = None,
                     spec: InstrumentSpec | None = None) -> Strategy:
    rc, spec = risk_config or RiskConfig(), spec or InstrumentSpec()
    costs = Costs.from_config(rc)
    p = ML_ONLY_PARAMS
    card = ml_source.info
    threshold = float(card["confidence_threshold"])
    seen = card.get("training_seen_until_ts")
    cid = _hash({"strategy": "ml_only", **p, "model_id": card["model_id"], "threshold": threshold,
                 "horizon": label_horizon, "schema": schema.id, "costs": costs.to_dict()})
    probs = ml_source.predict_frame(frame).set_index("timestamp")
    ts, close, atr = _atr_close(frame, candles_1h)
    pos = {int(t): i for i, t in enumerate(ts)}
    sigs, in_sample = {}, 0
    for t, row in probs.iterrows():
        t = int(t)
        if seen is not None and t < int(seen):
            in_sample += 1
            continue
        pr = {ML_SELL: row["p_sell"], 0: row["p_hold"], ML_BUY: row["p_buy"]}
        cls = max(CLASSES, key=lambda c: pr[c])
        if cls not in (ML_BUY, ML_SELL) or pr[cls] < threshold:
            continue
        side = BUY if cls == ML_BUY else SELL
        i = pos[t]
        model = {**card, "probabilities": {"SELL": float(row["p_sell"]), "HOLD": float(row["p_hold"]),
                                           "BUY": float(row["p_buy"])},
                 "out_of_sample": True, "mode": "ml_only", "used_in_decision": True}
        sig = baseline_signal(strategy="ml_only", config_id=cid, side=side, symbol=symbol,
                              timeframe=schema.base_timeframe, open_ts=t, close=close[i], atr=atr[i],
                              stop_atr=p["stop_atr"], target_rr=p["target_net_rr"], expiry_bars=p["expiry_bars"],
                              schema_id=schema.id, costs=costs, spec=spec, model=model,
                              evidence=[{"source": "ml", "name": "ml_only", "probability": float(pr[cls])}])
        if sig:
            sigs[sig.signal_ts] = sig
    s = Strategy(sigs, info={"config_id": cid, "params": p, "model_id": card["model_id"], "threshold": threshold,
                             "label_horizon_bars": label_horizon, "in_sample_rows_skipped": in_sample,
                             "feature_schema_id": schema.id})
    s.name, s.uses_ml, s.max_holding_bars = "ml_only", True, int(label_horizon)
    return s


__all__ = ["BASELINE_VERSION", "BuyAndHold", "EMA_PARAMS", "HoldStrategy", "ML_ONLY_PARAMS", "STRATEGIES",
           "SignalEngineStrategy", "Strategy", "baseline_signal", "ema_cross_strategy", "feature_frame",
           "ml_only_strategy"]
