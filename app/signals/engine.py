"""SignalEngine: one decision per closed base candle - rules G1..G9 in docs/SIGNAL_RULES.md.

``evaluate(inputs, recent_passes)`` is a pure function of
- the inputs known at the close of the decision candle (SMC views as of that
  close, the candle's feature row, its ML prediction), and
- which earlier candles inside the dedupe window passed every gate (G9),
so a decision never changes when later candles arrive (non-repainting).

G1 data      required inputs present and valid, else NO signal at all (status "unavailable")
G2 SMC       bias (confluence net score), trend, fresh trigger, location
G3 HTF       higher-timeframe trend agreement
G4 ML        research-candidate model, mode off | veto | confirm | signal
G5 technical feature-based confirmations
G6 volatility regime
G7 risk      protective stop, opposing-liquidity target, net R:R, reward vs costs
G8 confidence count of strong evidence families >= minimum
G9 duplicate one signal per setup (direction + anchoring BOS/CHoCH) within the dedupe window
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from app.data.timeframes import timeframe_to_ms
from app.signals.config import ENGINE_VERSION, SignalConfig
from app.signals.rules import (
    REQUIRED_FEATURES,
    confidence,
    confidence_gate,
    htf_gate,
    latest_closable_open,
    ml_gate,
    risk_reward,
    smc_gates,
    technical_gate,
    volatility_assessment,
    volatility_gate,
)
from app.signals.types import BUY, DIRECTION_WORD, HOLD, SELL, Gate, MLPrediction, Signal, SignalDecision
from app.smc.confluence import DEFAULT_WEIGHTS, ConfluenceConfig, confluence_report
from app.smc.engine import SMCView


@dataclass
class SignalInputs:
    """Everything known at ``as_of_ts`` (close of the decision candle opened at ``candle_open_ts``)."""
    symbol: str
    timeframe: str
    as_of_ts: int
    candle_open_ts: int
    base_view: SMCView | None
    htf_views: dict[str, SMCView]
    features: dict | None                 # feature values of the decision candle (sol_ta names)
    feature_schema_id: str
    ml: MLPrediction | None = None
    ml_issue: str | None = None           # why ml is None, if it is
    provenance: dict = field(default_factory=dict)


def _issue(code: str, detail: str) -> dict:
    return {"code": code, "detail": detail}


def _finite(x) -> bool:
    try:
        return math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


def _view_summary(view: SMCView, report: dict) -> dict:
    lb = view.last_break
    return {
        "trend": view.trend,
        "last_break": ({"id": lb.id, "type": lb.type, "label": lb.label, "direction": lb.direction,
                        "level": lb.upper, "confirmation_ts": lb.confirmation_ts} if lb else None),
        "zone": view.zone, "atr": view.atr, "last_close": view.last_close,
        "confluence": {"bullish_score": report["bullish_score"], "bearish_score": report["bearish_score"],
                       "net_score": report["net_score"], "context_bias": report["context_bias"],
                       "max_points": report["max_points"], "rule": report["context_bias_rule"],
                       "factors": [{k: f[k] for k in ("name", "direction", "bullish_points", "bearish_points", "reason")}
                                   for f in report["factors"]]},
        "engine_version": view.engine_version, "smc_config_id": view.config_id,
        "note": "SMC confluence weights are hand-set and not validated; HTF trends are a separate gate.",
    }


class SignalEngine:
    def __init__(self, config: SignalConfig | None = None) -> None:
        self.config = config or SignalConfig()
        c = self.config
        self.confluence = ConfluenceConfig(weights={**DEFAULT_WEIGHTS, "htf_alignment": 0.0},
                                           recent_bars=c.trigger_recent_bars, proximity_atr=c.proximity_atr,
                                           bias_threshold=c.smc_bias_threshold)
        self.step = timeframe_to_ms(c.base_timeframe)

    # ------------------------------------------------------------- G1 data
    def check_inputs(self, inp: SignalInputs) -> list[dict]:
        c, issues = self.config, []
        v = inp.base_view
        if inp.timeframe != c.base_timeframe:
            issues.append(_issue("timeframe_mismatch", f"inputs are {inp.timeframe}, engine expects {c.base_timeframe}"))
        if inp.as_of_ts != inp.candle_open_ts + self.step:
            issues.append(_issue("invalid_timestamp", "as_of_ts must be the close of the decision candle"))
        if v is None or v.last_candle_ts != inp.candle_open_ts:
            got = None if v is None else v.last_candle_ts
            issues.append(_issue("missing_market_data", f"decision candle {inp.candle_open_ts} not available "
                                                        f"(latest closed {c.base_timeframe} candle: {got})"))
            return issues
        if not (_finite(v.last_close) and v.last_close > 0):
            issues.append(_issue("invalid_market_data", f"last close {v.last_close!r} is not a positive price"))
        if v.atr is None or not (_finite(v.atr) and v.atr > 0):
            issues.append(_issue("atr_unavailable", "ATR is in warm-up (after the series start or a gap)"))
        for tf in c.higher_timeframes:
            hv = inp.htf_views.get(tf)
            need = latest_closable_open(inp.as_of_ts, tf)
            if hv is None or hv.last_candle_ts is None or hv.last_candle_ts < need:
                issues.append(_issue("htf_data_missing", f"{tf}: latest closed candle "
                                                         f"{None if hv is None else hv.last_candle_ts}, expected {need}"))
        f = inp.features
        if f is None:
            issues.append(_issue("features_unavailable", "no feature row for the decision candle"))
        else:
            bad = [k for k in REQUIRED_FEATURES if not _finite(f.get(k))]
            if bad:
                issues.append(_issue("features_unavailable", f"invalid features (warm-up/gap): {bad}"))
        if c.uses_ml:
            ml = inp.ml
            if ml is None:
                issues.append(_issue("ml_unavailable", inp.ml_issue or "no ML prediction for the decision candle"))
            else:
                probs = (ml.p_sell, ml.p_hold, ml.p_buy)
                if not all(_finite(p) and 0 <= p <= 1 for p in probs) or abs(sum(probs) - 1) > 1e-6:
                    issues.append(_issue("ml_invalid", f"probabilities {probs} are not a distribution"))
                if ml.model.get("feature_schema_id") != inp.feature_schema_id:
                    issues.append(_issue("ml_schema_mismatch", f"model schema {ml.model.get('feature_schema_id')} "
                                                               f"!= features {inp.feature_schema_id}"))
                if not ml.out_of_sample and not c.ml_allow_in_sample:
                    issues.append(_issue("ml_in_sample", "the decision candle lies in the model's training period "
                                                         f"(seen until {ml.model.get('training_seen_until_ts')})"))
        return issues

    # ------------------------------------------------------------ evaluate
    def _direction(self, d: str, inp: SignalInputs, report: dict, vol: dict) -> dict:
        c, v = self.config, inp.base_view
        gates, smc = smc_gates(d, v, report, c)
        g, htf = htf_gate(d, inp.htf_views, c)
        gates.append(g)
        g, ml = ml_gate(d, inp.ml, c)
        gates.append(g)
        g, tech = technical_gate(d, inp.features, c)
        gates.append(g)
        gates.append(volatility_gate(vol))
        rr_gates, rr = risk_reward(d, v, c)
        gates += rr_gates
        conf = None
        if all(x.passed for x in gates):
            conf = confidence(d, smc["score"], inp.ml, tech, htf, rr["risk_reward_net"], c)
            gates.append(confidence_gate(conf, c))
        return {"direction": d, "gates": gates, "passed": all(x.passed for x in gates), "smc": smc, "htf": htf,
                "ml": ml, "technical": tech, "rr": rr, "confidence": conf,
                "anchor": v.last_break.id if v.last_break else None}

    def evaluate(self, inp: SignalInputs, recent_passes=()) -> SignalDecision:
        """``recent_passes``: (as_of_ts, direction, anchor_id) of earlier candles that passed every gate."""
        c = self.config
        issues = self.check_inputs(inp)
        if issues:
            return SignalDecision(inp.symbol, inp.timeframe, inp.as_of_ts, "unavailable", None, issues, {})
        report = confluence_report(inp.base_view, {}, self.confluence)
        vol = volatility_assessment(inp.features, c)
        cands = {d: self._direction(d, inp, report, vol) for d in (BUY, SELL)}
        passed = {d: x["anchor"] for d, x in cands.items() if x["passed"]}

        notes: list[dict] = []
        direction = HOLD
        if len(passed) == 2:
            notes.append({"code": "conflicting_directions", "detail": "both BUY and SELL passed every gate"})
        elif len(passed) == 1:
            d = next(iter(passed))
            window_start = inp.as_of_ts - c.dedupe_window_bars * self.step
            dup = [t for t, dd, a in recent_passes if dd == d and a == passed[d] and window_start <= t < inp.as_of_ts]
            if dup:
                notes.append({"code": "duplicate_signal", "detail": f"setup {d}:{passed[d]} already passed at "
                                                                    f"{min(dup)} (within {c.dedupe_window_bars} candles)",
                              "first_signal_ts": min(dup)})
            else:
                direction = d
        sig = self._build(inp, direction, cands, report, vol, notes)
        return SignalDecision(inp.symbol, inp.timeframe, inp.as_of_ts, "evaluated", sig, [], passed)

    # --------------------------------------------------------------- build
    def _build(self, inp, direction, cands, report, vol, notes) -> Signal:
        c, v = self.config, inp.base_view
        model = None
        if inp.ml is not None:
            model = {**inp.ml.to_dict(), "mode": c.ml_mode, "used_in_decision": c.uses_ml}
        base = dict(symbol=inp.symbol, timeframe=inp.timeframe, signal_ts=inp.as_of_ts,
                    candle_open_ts=inp.candle_open_ts, entry_reference=v.last_close, model=model,
                    feature_schema_id=inp.feature_schema_id, smc_context=_view_summary(v, report), volatility=vol,
                    inputs={"decision_candle_open_ts": inp.candle_open_ts,
                            "last_closed_candle_ts": {inp.timeframe: v.last_candle_ts,
                                                      **{tf: hv.last_candle_ts for tf, hv in inp.htf_views.items()}},
                            **inp.provenance},
                    engine_version=ENGINE_VERSION, config_id=c.id)
        sid = f"sig:{inp.symbol.replace('/', '')}:{inp.timeframe}:{direction}:{inp.as_of_ts}:{c.id}"

        if direction == HOLD:
            rejected = [{"direction": d, "failed": [g.to_dict() for g in x["gates"] if not g.passed],
                         "passed": [g.name for g in x["gates"] if g.passed],
                         "levels": {k: x["rr"].get(k) for k in ("stop_loss", "take_profit", "risk_reward_net")}}
                        for d, x in cands.items()]
            reasons = notes + [{"code": g["code"], "direction": r["direction"], "detail": g["reason"]}
                               for r in rejected for g in r["failed"]]
            return Signal(signal_id=sid, direction=HOLD, valid_until_ts=None, stop_loss=None, take_profit=None,
                          risk_reward=None, risk_reward_net=None,
                          confidence={"level": None, "note": "HOLD: no actionable setup"},
                          evidence=[], invalidation=[], reasons=reasons,
                          htf_confirmation={d: x["htf"] for d, x in cands.items()},
                          technical={d: x["technical"] for d, x in cands.items()},
                          setup={d: {"anchor_break_id": x["anchor"], "passed_all_gates": x["passed"]}
                                 for d, x in cands.items()},
                          rejected=rejected, **base)

        x = cands[direction]
        rr, word = x["rr"], DIRECTION_WORD[direction]
        stop, tp, entry, atr = rr["stop_loss"], rr["take_profit"], v.last_close, v.atr
        valid_until = inp.as_of_ts + c.expiry_bars * self.step
        evidence = [{"source": "smc", "name": f["name"],
                     "points": f["bullish_points"] if direction == BUY else f["bearish_points"],
                     "reason": f["reason"], "objects": [e.get("id") for e in f["evidence"] if isinstance(e, dict)]}
                    for f in report["factors"] if (f["bullish_points"] if direction == BUY else f["bearish_points"]) > 0]
        evidence.append({"source": "htf", "name": "htf_confirmation", "reason": next(
            g.reason for g in x["gates"] if g.name == "htf_confirmation")})
        if inp.ml is not None:
            evidence.append({"source": "ml", "name": f"ml_{c.ml_mode}", "reason": next(
                g.reason for g in x["gates"] if g.name == "ml"), "model_id": inp.ml.model.get("model_id")})
        evidence += [{"source": "technical", "name": t["check"], "reason": t["detail"]}
                     for t in x["technical"]["checks"] if t["confirms"]]
        evidence.append({"source": "volatility", "name": "regime", "reason": f"{vol['regime']} ({vol['rule']})"})
        evidence.append({"source": "risk", "name": "risk_reward",
                         "reason": f"stop {stop:.6g} ({rr['stop_rule']}), target {tp:g} ({rr['target']['label']}), "
                                   f"R:R gross {rr['risk_reward']}, net {rr['risk_reward_net']}"})
        swing = rr["protective_swing"]
        beyond = "below" if direction == BUY else "above"
        invalidation = [
            {"type": "stop_loss", "price": stop,
             "description": f"price trades {beyond} {stop:.6g} (protective swing {swing['price']:g} "
                            f"{'-' if direction == BUY else '+'} buffer)"},
            {"type": "structure", "price": swing["price"],
             "description": f"a {inp.timeframe} close {beyond} the protective swing {swing['price']:g} breaks the "
                            f"{word} structure (opposite CHoCH/BOS)"},
            {"type": "expiry", "ts": valid_until,
             "description": f"not acted on within {c.expiry_bars} {inp.timeframe} candles"},
            {"type": "entry_drift", "max_atr": c.max_entry_drift_atr,
             "band": [entry - c.max_entry_drift_atr * atr, entry + c.max_entry_drift_atr * atr],
             "description": f"price moves more than {c.max_entry_drift_atr:g} ATR from the entry reference before entry"},
            {"type": "target_taken", "price": tp,
             "description": f"the target liquidity {tp:g} is swept or broken before entry"},
        ] + [{"type": "htf_trend", "timeframe": tf,
              "description": f"the {tf} trend turns {DIRECTION_WORD[BUY if direction == SELL else SELL]}"}
             for tf, h in x["htf"]["timeframes"].items() if h["aligned"]]
        return Signal(signal_id=sid, direction=direction, valid_until_ts=valid_until, stop_loss=stop, take_profit=tp,
                      risk_reward=rr["risk_reward"], risk_reward_net=rr["risk_reward_net"],
                      confidence=x["confidence"], evidence=evidence, invalidation=invalidation,
                      reasons=[{"code": "all_gates_passed", "detail": ", ".join(g.name for g in x["gates"])}],
                      htf_confirmation=x["htf"], technical=x["technical"],
                      setup={"key": f"{direction}:{x['anchor']}", "anchor_break_id": x["anchor"],
                             "protective_swing": swing, "target": rr["target"], "stop_rule": rr["stop_rule"],
                             "triggers": x["smc"]["triggers"]},
                      **base)


__all__ = ["SignalEngine", "SignalInputs", "Gate"]
