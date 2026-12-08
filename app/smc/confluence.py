"""Confluence report - rules C1-C9 in docs/SMC_RULES.md.

A transparent, descriptive summary of the SMC context at one moment. It never
creates orders or BUY/SELL signals, and its weights are NOT optimised or
validated: no SMC rule in this project has a demonstrated trading edge.

Every factor returns bullish and bearish points (0 .. its weight), the reason
in words and the objects it used as evidence:

C1 structure        trend = direction of the latest confirmed BOS/CHoCH.
C2 break            a BOS/CHoCH confirmed within the last ``recent_bars`` base candles.
C3 fvg              a valid FVG containing the price or within ``proximity_atr`` x ATR
                    of it; points = weight x (1 - distance / (proximity_atr x ATR)).
                    Bullish FVGs count bullish, bearish FVGs bearish.
C4 order_block      same as C3 with valid order blocks.
C5 liquidity_sweep  a sweep confirmed within the last ``recent_bars`` candles: a
                    sell-side sweep counts bullish, a buy-side sweep bearish.
C6 premium_discount price in the discount half of the dealing range counts bullish,
                    in the premium half bearish; equilibrium, outside the range or
                    no range: 0.
C7 htf_alignment    each higher timeframe gets weight / (number of HTFs) for its trend.
C8 scores           bullish_score / bearish_score = sum of points (0-100 each);
                    net = bullish - bearish.
C9 context_bias     "bullish" if net >= bias_threshold, "bearish" if net <= -bias_threshold,
                    else "neutral". A description of the context, not an instruction.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from app.smc.engine import SMCView
from app.smc.types import BEARISH, BULLISH, SMCObject

DISCLAIMER = ("Descriptive market-structure context only. Not a trading signal: no order is created "
              "from this report. The weights are not optimised or validated, and no SMC rule in this "
              "project has a demonstrated statistical edge.")

DEFAULT_WEIGHTS = {"structure": 20.0, "break": 15.0, "fvg": 10.0, "order_block": 15.0,
                   "liquidity_sweep": 15.0, "premium_discount": 10.0, "htf_alignment": 15.0}


@dataclass(frozen=True)
class ConfluenceConfig:
    weights: dict = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    recent_bars: int = 24          # C2, C5
    proximity_atr: float = 1.0     # C3, C4
    bias_threshold: float = 20.0   # C9

    def __post_init__(self) -> None:
        if set(self.weights) != set(DEFAULT_WEIGHTS):
            raise ValueError(f"ConfluenceConfig.weights needs exactly {sorted(DEFAULT_WEIGHTS)}")
        if any(w < 0 for w in self.weights.values()) or sum(self.weights.values()) <= 0:
            raise ValueError("ConfluenceConfig.weights must be >= 0 with a positive sum")
        if self.recent_bars < 1 or self.proximity_atr <= 0 or self.bias_threshold < 0:
            raise ValueError("ConfluenceConfig: recent_bars >= 1, proximity_atr > 0, bias_threshold >= 0")

    def to_dict(self) -> dict:
        return asdict(self)


def _factor(name: str, cfg: ConfluenceConfig, bull: float, bear: float, reason: str, evidence: list) -> dict:
    w = cfg.weights[name]
    bull_pts, bear_pts = round(w * bull, 4), round(w * bear, 4)
    direction = BULLISH if bull_pts > bear_pts else BEARISH if bear_pts > bull_pts else "neutral"
    return {"name": name, "weight": w, "direction": direction,
            "bullish_strength": round(bull, 4), "bearish_strength": round(bear, 4),
            "bullish_points": bull_pts, "bearish_points": bear_pts, "reason": reason, "evidence": evidence}


def _ref(o: SMCObject, t: int, **extra) -> dict:
    return {"id": o.id, "type": o.type, "direction": o.direction, "upper": o.upper, "lower": o.lower,
            "status": o.status_at(t), "confirmation_ts": o.confirmation_ts, **extra}


def _bars_ago(view: SMCView, o: SMCObject) -> int:
    return view.last_index - o.confirm_index


def _structure(view: SMCView, cfg: ConfluenceConfig) -> dict:
    b = view.last_break
    if b is None:
        return _factor("structure", cfg, 0, 0, "no confirmed BOS/CHoCH yet: trend undefined", [])
    bull = 1.0 if b.direction == BULLISH else 0.0
    return _factor("structure", cfg, bull, 1.0 - bull,
                   f"trend is {b.direction}: latest confirmed break is a {b.direction} {b.label} "
                   f"of the swing at {b.upper:g}", [_ref(b, view.as_of_ts)])


def _break(view: SMCView, cfg: ConfluenceConfig) -> dict:
    recent = [b for b in view.objects["structure"] if _bars_ago(view, b) < cfg.recent_bars]
    if not recent:
        return _factor("break", cfg, 0, 0, f"no BOS/CHoCH in the last {cfg.recent_bars} candles", [])
    b = recent[-1]
    bull = 1.0 if b.direction == BULLISH else 0.0
    return _factor("break", cfg, bull, 1.0 - bull,
                   f"{b.direction} {b.label} confirmed {_bars_ago(view, b)} candle(s) ago "
                   f"(close beyond {b.upper:g})", [_ref(b, view.as_of_ts, bars_ago=_bars_ago(view, b))])


def _proximity(name: str, collection: str, view: SMCView, cfg: ConfluenceConfig) -> dict:
    price, atr, t = view.last_close, view.atr, view.as_of_ts
    if price is None:
        return _factor(name, cfg, 0, 0, "no candle closed yet", [])
    reach = cfg.proximity_atr * atr if atr else 0.0
    best: dict[str, tuple[float, SMCObject, float]] = {}
    for o in view.active(collection):
        distance = 0.0 if o.lower <= price <= o.upper else min(abs(price - o.upper), abs(price - o.lower))
        if distance == 0.0:
            strength = 1.0
        elif reach > 0 and distance <= reach:
            strength = 1.0 - distance / reach
        else:
            continue
        if o.direction not in best or strength > best[o.direction][0]:
            best[o.direction] = (strength, o, distance)
    label = "FVG" if collection == "fvgs" else "order block"
    if not best:
        why = (f"no valid {label} contains the price or lies within {cfg.proximity_atr:g} ATR"
               if atr else f"no valid {label} contains the price (ATR in warm-up: proximity not measured)")
        return _factor(name, cfg, 0, 0, why, [])
    parts, evidence = [], []
    for direction in (BULLISH, BEARISH):
        if direction in best:
            strength, o, distance = best[direction]
            where = "price inside it" if distance == 0 else f"{distance / atr:.2f} ATR away"
            parts.append(f"{direction} {label} [{o.lower:g}, {o.upper:g}] ({where})")
            extra = {"distance": distance, "strength": strength, "mitigation_pct": o.value_at(t)}
            if collection == "order_blocks":
                extra["ob_strength"] = o.meta.get("strength")
            evidence.append(_ref(o, t, **extra))
    return _factor(name, cfg, best.get(BULLISH, (0.0,))[0], best.get(BEARISH, (0.0,))[0],
                   "; ".join(parts), evidence)


def _sweep(view: SMCView, cfg: ConfluenceConfig) -> dict:
    recent = [s for s in view.objects["sweeps"] if _bars_ago(view, s) < cfg.recent_bars]
    if not recent:
        return _factor("liquidity_sweep", cfg, 0, 0, f"no liquidity sweep in the last {cfg.recent_bars} candles", [])
    latest = {}
    for s in recent:
        latest[s.direction] = s
    parts = []
    for direction, s in sorted(latest.items()):
        side = "sell-side" if direction == BULLISH else "buy-side"
        pool = " (equal highs/lows pool)" if s.meta.get("pool_swept") else ""
        parts.append(f"{side} liquidity at {s.upper:g}{pool} swept {_bars_ago(view, s)} candle(s) ago "
                     f"-> {direction}")
    return _factor("liquidity_sweep", cfg, 1.0 if BULLISH in latest else 0.0, 1.0 if BEARISH in latest else 0.0,
                   "; ".join(parts), [_ref(s, view.as_of_ts, bars_ago=_bars_ago(view, s)) for s in latest.values()])


def _premium_discount(view: SMCView, cfg: ConfluenceConfig) -> dict:
    z = view.zone
    zone = z["zone"]
    evidence = [_ref(view.dealing_range, view.as_of_ts, position_pct=z.get("position_pct"))] if view.dealing_range else []
    if zone == "discount":
        return _factor("premium_discount", cfg, 1.0, 0.0,
                       f"price in the discount half of the dealing range ({z['position_pct']:.1f}%)", evidence)
    if zone == "premium":
        return _factor("premium_discount", cfg, 0.0, 1.0,
                       f"price in the premium half of the dealing range ({z['position_pct']:.1f}%)", evidence)
    reasons = {"equilibrium": f"price at equilibrium ({(z.get('position_pct') or 0):.1f}%): no side favoured",
               "above_range": "price above the dealing range: range no longer contains price",
               "below_range": "price below the dealing range: range no longer contains price"}
    return _factor("premium_discount", cfg, 0, 0, reasons.get(zone, z.get("reason", "range undefined")), evidence)


def _htf(htf_views: dict[str, SMCView], cfg: ConfluenceConfig) -> dict:
    if not htf_views:
        return _factor("htf_alignment", cfg, 0, 0, "no higher timeframe supplied", [])
    share = 1.0 / len(htf_views)
    bull = bear = 0.0
    parts, evidence = [], []
    for tf, v in htf_views.items():
        if v.trend == BULLISH:
            bull += share
        elif v.trend == BEARISH:
            bear += share
        parts.append(f"{tf} trend {v.trend or 'undefined'}")
        evidence.append({"timeframe": tf, "trend": v.trend, "last_closed_candle_ts": v.last_candle_ts,
                         "last_break_id": v.last_break.id if v.last_break else None})
    return _factor("htf_alignment", cfg, bull, bear, "; ".join(parts), evidence)


def confluence_report(view: SMCView, htf_views: dict[str, SMCView] | None = None,
                      cfg: ConfluenceConfig | None = None) -> dict:
    """C1-C9 for one point in time. ``htf_views`` must be views as of the same time."""
    cfg = cfg or ConfluenceConfig()
    htf_views = htf_views or {}
    for tf, v in htf_views.items():
        if v.as_of_ts != view.as_of_ts:
            raise ValueError(f"{tf} view is as of {v.as_of_ts}, base view as of {view.as_of_ts}")
    factors = [
        _structure(view, cfg), _break(view, cfg),
        _proximity("fvg", "fvgs", view, cfg), _proximity("order_block", "order_blocks", view, cfg),
        _sweep(view, cfg), _premium_discount(view, cfg), _htf(htf_views, cfg),
    ]
    bull = round(sum(f["bullish_points"] for f in factors), 4)
    bear = round(sum(f["bearish_points"] for f in factors), 4)
    net = round(bull - bear, 4)
    bias = BULLISH if net >= cfg.bias_threshold else BEARISH if net <= -cfg.bias_threshold else "neutral"
    return {
        "symbol": view.symbol, "timeframe": view.timeframe, "as_of_ts": view.as_of_ts,
        "last_candle_ts": view.last_candle_ts, "last_close": view.last_close, "atr": view.atr,
        "higher_timeframes": list(htf_views), "engine_version": view.engine_version, "config_id": view.config_id,
        "confluence_config": cfg.to_dict(), "max_points": sum(cfg.weights.values()),
        "factors": factors, "bullish_score": bull, "bearish_score": bear, "net_score": net,
        "context_bias": bias,
        "context_bias_rule": f"net >= {cfg.bias_threshold:g} bullish, net <= -{cfg.bias_threshold:g} bearish, "
                             f"otherwise neutral",
        "analysis_only": True, "orders_created": 0, "disclaimer": DISCLAIMER,
    }
