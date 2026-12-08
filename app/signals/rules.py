"""Decision rules (gates) for one direction - G2..G8 in docs/SIGNAL_RULES.md.

Each evidence family is judged on its own scale against its own documented
threshold; families are never averaged into one number:

- SMC confluence points come from ``app.smc.confluence`` (the HTF factor is
  weighted 0 there, because HTF agreement is a separate gate).
- ML probabilities come from a registered research-candidate model.
- Technical checks read existing ``sol_ta`` feature values (no indicator math here).
- Volatility uses ATR% and realised-volatility features.
- Risk/reward is computed from SMC structure (protective swing, opposing liquidity)
  with the same CostModel as the ML labels.
"""

from __future__ import annotations

import math

from app.data.timeframes import timeframe_to_ms
from app.signals.config import CONFIDENCE_LEVELS, SignalConfig
from app.signals.types import BUY, DIRECTION_WORD, OPPOSITE, SELL, Gate, MLPrediction
from app.smc.engine import SMCView

TECHNICAL_FEATURES = ("ema_spread_20_50", "macd_hist_pct", "di_spread_14", "rsi_14", "adx_14")
VOLATILITY_FEATURES = ("atr_pct_14", "volatility_24", "volatility_168", "bb_width_pct_20")
REQUIRED_FEATURES = TECHNICAL_FEATURES + VOLATILITY_FEATURES


def _r(x, nd=6):
    return None if x is None else round(float(x), nd)


# ------------------------------------------------------------------ G2 SMC

def smc_gates(direction: str, view: SMCView, report: dict, cfg: SignalConfig) -> tuple[list[Gate], dict]:
    word = DIRECTION_WORD[direction]
    score = report["bullish_score"] if direction == BUY else report["bearish_score"]
    factors = {f["name"]: f for f in report["factors"]}
    points = {n: (f["bullish_points"] if direction == BUY else f["bearish_points"]) for n, f in factors.items()}
    gates = [Gate("smc_bias", report["context_bias"] == word,
                  f"SMC confluence net {report['net_score']:+g} (bullish {report['bullish_score']:g} / bearish "
                  f"{report['bearish_score']:g}); {word} bias needs net "
                  f"{'>=' if direction == BUY else '<='} {'' if direction == BUY else '-'}{cfg.smc_bias_threshold:g}",
                  "smc_confluence_insufficient", report["net_score"])]
    if cfg.require_trend_alignment:
        gates.append(Gate("smc_trend", view.trend == word,
                          f"base trend is {view.trend or 'undefined'} (latest BOS/CHoCH), signal needs {word}",
                          "smc_trend_mismatch", view.trend))
    fired = [n for n in cfg.triggers if points.get(n, 0) > 0]
    gates.append(Gate("smc_trigger", bool(fired),
                      (f"fresh {word} SMC event: {', '.join(fired)}" if fired else
                       f"no fresh {word} trigger among {list(cfg.triggers)} "
                       f"(break/sweep within {cfg.trigger_recent_bars} candles, OB/FVG within {cfg.proximity_atr:g} ATR)"),
                      "smc_no_trigger", fired))
    if cfg.block_premium_buys:
        bad = "premium" if direction == BUY else "discount"
        zone = view.zone.get("zone")
        gates.append(Gate("smc_location", zone != bad,
                          f"price zone {zone}; a {direction} is not taken in {bad}", "smc_poor_location", zone))
    info = {"score": score, "points": points, "triggers": fired}
    return gates, info


# ------------------------------------------------------------- G3 HTF

def htf_gate(direction: str, htf_views: dict[str, SMCView], cfg: SignalConfig) -> tuple[Gate, dict]:
    word = DIRECTION_WORD[direction]
    other = DIRECTION_WORD[OPPOSITE[direction]]
    per = {tf: {"trend": v.trend, "aligned": None if v.trend is None else v.trend == word,
                "last_closed_candle_ts": v.last_candle_ts,
                "last_break": ({"id": v.last_break.id, "type": v.last_break.type,
                                "direction": v.last_break.direction, "level": v.last_break.upper,
                                "confirmation_ts": v.last_break.confirmation_ts} if v.last_break else None)}
           for tf, v in htf_views.items()}
    agree = sum(1 for p in per.values() if p["trend"] == word)
    oppose = sum(1 for p in per.values() if p["trend"] == other)
    ok = agree >= cfg.htf_min_agree and oppose <= cfg.htf_max_oppose
    rule = f"needs >= {cfg.htf_min_agree} agreeing and <= {cfg.htf_max_oppose} opposing higher-timeframe trends"
    reason = ", ".join(f"{tf} {p['trend'] or 'undefined'}" for tf, p in per.items()) + f"; {rule}"
    info = {"timeframes": per, "agree": agree, "oppose": oppose, "total": len(per), "rule": rule, "passed": ok}
    return Gate("htf_confirmation", ok, reason, "htf_not_confirmed", {"agree": agree, "oppose": oppose}), info


# --------------------------------------------------------------- G4 ML

def ml_lean(ml: MLPrediction, direction: str) -> float:
    """Share of the model's directional probability that goes to ``direction`` (0.5 = no lean)."""
    p_dir, p_opp = ml.p(direction), ml.p(OPPOSITE[direction])
    return p_dir / (p_dir + p_opp) if p_dir + p_opp > 0 else 0.5


def ml_gate(direction: str, ml: MLPrediction | None, cfg: SignalConfig) -> tuple[Gate, dict]:
    if not cfg.uses_ml:
        return Gate("ml", True, "ML not used (ml_mode=off)", "", None), {"mode": "off"}
    opp = OPPOSITE[direction]
    p_dir, p_opp, lean = ml.p(direction), ml.p(opp), ml_lean(ml, direction)
    info = {"mode": cfg.ml_mode, "p_direction": _r(p_dir), "p_opposite": _r(p_opp), "p_hold": _r(ml.p_hold),
            "lean": _r(lean, 4), "predicted": ml.predicted}
    probs = f"P({direction}) {p_dir:.3f}, P({opp}) {p_opp:.3f}, lean {lean:.3f}"
    if 1.0 - lean >= cfg.ml_conflict_lean:
        return Gate("ml", False, f"ML leans {opp} ({probs}; opposite lean >= {cfg.ml_conflict_lean:g}): "
                                 "ML/SMC conflict", "ml_smc_conflict", info), info
    if cfg.ml_mode == "veto":
        return Gate("ml", True, f"no ML conflict ({probs})", "", info), info
    if cfg.ml_mode == "confirm":
        return Gate("ml", lean >= cfg.ml_min_lean, f"{probs}; confirm needs lean >= {cfg.ml_min_lean:g}",
                    "ml_confidence_insufficient", info), info
    threshold = float(ml.model.get("confidence_threshold", 1.0))
    ok = ml.predicted == direction and p_dir >= threshold
    return Gate("ml", ok, f"model predicts {ml.predicted} ({probs}); signal mode needs a {direction} prediction "
                          f"with P >= the model's threshold {threshold:g}", "ml_confidence_insufficient", info), info


# --------------------------------------------------------- G5 technical

def technical_gate(direction: str, f: dict, cfg: SignalConfig) -> tuple[Gate, dict]:
    s = 1 if direction == BUY else -1
    checks = [
        ("ema_trend", s * f["ema_spread_20_50"] > 0, f"EMA20 vs EMA50 spread {f['ema_spread_20_50']:+.4%}"),
        ("macd_momentum", s * f["macd_hist_pct"] > 0, f"MACD histogram {f['macd_hist_pct']:+.5%} of price"),
        ("directional_movement", s * f["di_spread_14"] > 0, f"+DI - -DI = {f['di_spread_14']:+.2f}"),
        ("rsi_not_extreme", f["rsi_14"] <= cfg.rsi_overbought if direction == BUY else f["rsi_14"] >= cfg.rsi_oversold,
         f"RSI14 {f['rsi_14']:.1f} ({'<=' if direction == BUY else '>='} "
         f"{cfg.rsi_overbought if direction == BUY else cfg.rsi_oversold:g} required: no chasing)"),
        ("trend_strength", f["adx_14"] >= cfg.adx_min, f"ADX14 {f['adx_14']:.1f} (>= {cfg.adx_min:g})"),
    ]
    rows = [{"check": n, "confirms": bool(ok), "detail": d} for n, ok, d in checks]
    n_ok = sum(r["confirms"] for r in rows)
    info = {"checks": rows, "confirmations": n_ok, "total": len(rows), "required": cfg.technical_min_confirmations}
    return Gate("technical", n_ok >= cfg.technical_min_confirmations,
                f"{n_ok}/{len(rows)} technical checks confirm {direction} (need {cfg.technical_min_confirmations})",
                "technical_confirmation_insufficient", n_ok), info


# -------------------------------------------------------- G6 volatility

def volatility_assessment(f: dict, cfg: SignalConfig) -> dict:
    atr_pct, v24, v168 = f["atr_pct_14"], f["volatility_24"], f["volatility_168"]
    ratio = v24 / v168 if v168 > 0 else math.inf
    if atr_pct < cfg.min_atr_pct:
        regime = "too_quiet"
    elif atr_pct > cfg.max_atr_pct:
        regime = "extreme"
    elif ratio > cfg.max_vol_ratio:
        regime = "shock"
    elif ratio > 1.5:
        regime = "expanding"
    elif ratio < 0.75:
        regime = "contracting"
    else:
        regime = "normal"
    return {"regime": regime, "atr_pct_14": _r(atr_pct), "volatility_24": _r(v24), "volatility_168": _r(v168),
            "vol_ratio_24_168": _r(ratio, 4) if math.isfinite(ratio) else None,
            "bb_width_pct_20": _r(f["bb_width_pct_20"]), "tradable": regime not in ("too_quiet", "extreme", "shock"),
            "rule": f"blocked if ATR% < {cfg.min_atr_pct:.2%}, ATR% > {cfg.max_atr_pct:.2%} or "
                    f"vol24/vol168 > {cfg.max_vol_ratio:g}"}


def volatility_gate(vol: dict) -> Gate:
    return Gate("volatility", vol["tradable"], f"volatility regime {vol['regime']} ({vol['rule']})",
                "volatility_unsuitable", vol["regime"])


# ------------------------------------------------------ G7 risk/reward

def _latest_swing(view: SMCView, kind: str, below: float | None = None, above: float | None = None):
    best = None
    for s in view.objects["swings"]:
        if s.type != kind:
            continue
        if below is not None and not s.upper < below:
            continue
        if above is not None and not s.upper > above:
            continue
        best = s                     # objects are in confirmation order: keep the latest
    return best


def _nearest_liquidity(view: SMCView, direction: str, entry: float):
    cands = []
    for coll in ("liquidity_levels", "liquidity_pools"):
        for o in view.active(coll):
            side = o.meta.get("side")
            if direction == BUY and side == "buy_side" and o.upper > entry:
                cands.append(o)
            elif direction == SELL and side == "sell_side" and o.upper < entry:
                cands.append(o)
    if not cands:
        return None
    return min(cands, key=lambda o: abs(o.upper - entry))


def risk_reward(direction: str, view: SMCView, cfg: SignalConfig) -> tuple[list[Gate], dict]:
    entry, atr = view.last_close, view.atr
    buy = direction == BUY
    swing = _latest_swing(view, "swing_low", below=entry) if buy else _latest_swing(view, "swing_high", above=entry)
    info: dict = {"entry_reference": entry, "atr": _r(atr), "stop_loss": None, "take_profit": None,
                  "risk_reward": None, "risk_reward_net": None}
    if swing is None:
        side = "low below" if buy else "high above"
        return [Gate("stop_loss", False, f"no confirmed protective swing {side} the entry reference {entry:g}",
                     "invalid_stop_loss", None)], info
    raw = swing.upper - cfg.stop_buffer_atr * atr if buy else swing.upper + cfg.stop_buffer_atr * atr
    dist = abs(entry - raw)
    info["protective_swing"] = {"id": swing.id, "price": swing.upper, "label": swing.label,
                                "confirmation_ts": swing.confirmation_ts}
    if dist > cfg.max_stop_atr * atr:
        return [Gate("stop_loss", False, f"stop {raw:g} is {dist / atr:.2f} ATR from entry (max {cfg.max_stop_atr:g})",
                     "invalid_stop_loss", _r(dist / atr, 4))], info
    stop, note = raw, f"{cfg.stop_buffer_atr:g} ATR beyond the protective swing {swing.upper:g}"
    if dist < cfg.min_stop_atr * atr:
        stop = entry - cfg.min_stop_atr * atr if buy else entry + cfg.min_stop_atr * atr
        note = f"protective swing {swing.upper:g} is closer than {cfg.min_stop_atr:g} ATR: stop widened to {cfg.min_stop_atr:g} ATR"
    if stop <= 0 or (buy and not stop < entry) or (not buy and not stop > entry):
        return [Gate("stop_loss", False, f"stop {stop:g} is not on the protective side of entry {entry:g}",
                     "invalid_stop_loss", stop)], info
    info["stop_loss"], info["stop_rule"] = stop, note
    gates = [Gate("stop_loss", True, f"stop {stop:.6g}: {note}", "", _r(abs(entry - stop) / atr, 4))]

    target = _nearest_liquidity(view, direction, entry)
    if target is None:
        gates.append(Gate("take_profit", False, f"no active {'buy' if buy else 'sell'}-side liquidity "
                                                f"{'above' if buy else 'below'} the entry: no target", "no_target", None))
        return gates, info
    tp = target.upper
    info["take_profit"] = tp
    info["target"] = {"id": target.id, "label": target.label, "price": tp, "type": target.type}
    gates.append(Gate("take_profit", True, f"nearest opposing liquidity {target.label} at {tp:g}", "", tp))

    costs = cfg.costs
    risk_px, reward_px = abs(entry - stop), abs(tp - entry)
    rr = reward_px / risk_px
    if buy:
        reward_net, risk_net = float(costs.long_return(entry, tp)), -float(costs.long_return(entry, stop))
    else:
        reward_net, risk_net = float(costs.short_return(entry, tp)), -float(costs.short_return(entry, stop))
    rr_net = reward_net / risk_net if risk_net > 0 else None
    info.update(risk_reward=_r(rr, 4), risk_reward_net=_r(rr_net, 4), reward_pct=_r(reward_px / entry),
                risk_pct=_r(risk_px / entry), net_reward_pct=_r(reward_net), net_risk_pct=_r(risk_net),
                round_trip_cost=costs.round_trip_cost)
    min_reward = cfg.min_reward_cost_multiple * costs.round_trip_cost
    gates.append(Gate("reward_vs_costs", reward_px / entry >= min_reward,
                      f"target {reward_px / entry:.2%} away; needs >= {cfg.min_reward_cost_multiple:g} x round-trip "
                      f"cost {costs.round_trip_cost:.2%} = {min_reward:.2%}", "target_too_close", _r(reward_px / entry)))
    ok = rr_net is not None and rr_net >= cfg.min_rr
    gates.append(Gate("risk_reward", ok, f"net R:R {rr_net if rr_net is None else round(rr_net, 3)} (gross {rr:.3f}); "
                                         f"needs >= {cfg.min_rr:g} after costs", "invalid_risk_reward", info["risk_reward_net"]))
    return gates, info


# ------------------------------------------------------ G8 confidence

def confidence(direction: str, smc_score: float, ml: MLPrediction | None, tech: dict, htf: dict, rr_net: float,
               cfg: SignalConfig) -> dict:
    """Count of strong, independent evidence families (each against its own threshold). Not a probability."""
    fam = {
        "smc_confluence": {"value": smc_score, "strong": smc_score >= cfg.smc_strong_score,
                           "rule": f"directional SMC points >= {cfg.smc_strong_score:g}"},
        "technical": {"value": f"{tech['confirmations']}/{tech['total']}", "strong": tech["confirmations"] == tech["total"],
                      "rule": "every technical check confirms"},
        "htf": {"value": f"{htf['agree']}/{htf['total']}", "strong": htf["total"] > 0 and htf["agree"] == htf["total"],
                "rule": "every higher timeframe agrees"},
        "risk_reward": {"value": rr_net, "strong": rr_net >= cfg.rr_strong, "rule": f"net R:R >= {cfg.rr_strong:g}"},
    }
    if cfg.ml_mode in ("confirm", "signal"):
        lean = ml_lean(ml, direction)
        fam["ml_lean"] = {"value": _r(lean, 4), "strong": lean >= cfg.ml_strong_lean,
                          "rule": f"P({direction}) / (P(BUY) + P(SELL)) >= {cfg.ml_strong_lean:g} "
                                  "(research candidate model)"}
    strong = sum(1 for v in fam.values() if v["strong"])
    score = strong / len(fam)
    level = "high" if score >= 0.75 else "medium" if score >= 0.4 else "low"
    return {"level": level, "score": round(score, 4), "strong_families": strong, "families": len(fam),
            "components": fam, "calibrated": False,
            "rule": "level = share of evidence families that are strong: high >= 0.75, medium >= 0.40, else low",
            "note": "Rule-based strength of agreement, not a probability of profit. ML confidence and SMC "
                    "confluence are reported separately and never averaged."}


def confidence_gate(conf: dict, cfg: SignalConfig) -> Gate:
    ok = CONFIDENCE_LEVELS.index(conf["level"]) >= CONFIDENCE_LEVELS.index(cfg.min_confidence)
    return Gate("confidence", ok, f"confidence {conf['level']} ({conf['strong_families']}/{conf['families']} "
                                  f"families strong); minimum {cfg.min_confidence}", "confidence_below_minimum",
                conf["level"])


def latest_closable_open(as_of_ts: int, timeframe: str) -> int:
    step = timeframe_to_ms(timeframe)
    return (int(as_of_ts) // step) * step - step
