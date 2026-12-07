"""Chart drawing objects for a point-in-time SMC view (used by the API/dashboard later).

Every object has the same shape:
  id, type, direction, timeframe, start_ts, end_ts, upper, lower, midpoint,
  status, label, shape, metadata
Timestamps are UTC ms candle OPEN times, except ``end_ts`` of a finished object,
which is the CLOSE time of the candle that ended it. ``end_ts`` = as_of_ts with
metadata.extends_right = true means "still alive, extend to the latest candle".

shape: "marker" (single point), "line" (horizontal segment), "box" (rectangle).
Unconfirmed swing candidates carry status "unconfirmed" and metadata.confirmed = false;
nothing else in the output is unconfirmed.
"""

from __future__ import annotations

from app.smc.engine import SMCView
from app.smc.types import SMCObject


def _obj(o: SMCObject, view: SMCView, *, type_: str, shape: str, start_ts: int, end_ts: int | None,
         upper: float, lower: float, label: str | None, **meta) -> dict:
    t = view.as_of_ts
    end = o.end_ts_at(t)
    finished = end is not None
    return {
        "id": o.id, "type": type_, "direction": o.direction, "timeframe": o.timeframe,
        "start_ts": start_ts, "end_ts": end_ts if end_ts is not None else (end if finished else t),
        "upper": upper, "lower": lower, "midpoint": (upper + lower) / 2.0,
        "status": o.status_at(t), "label": label, "shape": shape,
        "metadata": {"confirmed": True, "detection_ts": o.detection_ts, "confirmation_ts": o.confirmation_ts,
                     "extends_right": end_ts is None and not finished, "valid": o.valid_at(t), **meta},
    }


def _swings(view: SMCView) -> list[dict]:
    out = []
    for o in view.objects["swings"]:
        label = o.label or ("H" if o.type == "swing_high" else "L")
        out.append(_obj(o, view, type_="swing", shape="marker", start_ts=o.detection_ts, end_ts=o.detection_ts,
                        upper=o.upper, lower=o.lower, label=label, kind=o.meta["kind"],
                        position="above" if o.type == "swing_high" else "below"))
    for s in view.tentative_swings:
        kind = s["type"].removeprefix("swing_")
        out.append({
            "id": f"tentative:{view.symbol.replace('/', '')}:{view.timeframe}:{s['type']}:{s['detection_ts']}",
            "type": "swing", "direction": "neutral", "timeframe": view.timeframe,
            "start_ts": s["detection_ts"], "end_ts": s["detection_ts"],
            "upper": s["price_level"], "lower": s["price_level"], "midpoint": s["price_level"],
            "status": "unconfirmed", "label": "H?" if kind == "high" else "L?", "shape": "marker",
            "metadata": {"confirmed": False, "kind": kind, "confirmable_at": s["confirmable_at"],
                         "position": "above" if kind == "high" else "below", "note": s["note"]},
        })
    return out


def _structure(view: SMCView) -> list[dict]:
    return [_obj(o, view, type_=o.type, shape="line", start_ts=o.meta["swing_ts"], end_ts=o.detection_ts,
                 upper=o.upper, lower=o.lower, label=o.label, swing_id=o.meta["swing_id"],
                 break_price=o.meta["break_price"])
            for o in view.objects["structure"]]


def _zones(view: SMCView, collection: str) -> list[dict]:
    out = []
    t = view.as_of_ts
    for o in view.objects[collection]:
        meta = {"mitigation_pct": o.value_at(t)}
        if collection == "fvgs":
            meta.update(size_pct=o.meta["size_pct"])
        else:
            meta.update(strength=o.meta["strength"], break_id=o.meta["break_id"], break_type=o.meta["break_type"])
        out.append(_obj(o, view, type_=o.type, shape="box", start_ts=o.detection_ts, end_ts=None,
                        upper=o.upper, lower=o.lower, label=o.label, **meta))
    return out


def _liquidity(view: SMCView) -> list[dict]:
    out = []
    for o in view.objects["liquidity_levels"] + view.objects["liquidity_pools"]:
        out.append(_obj(o, view, type_=o.type, shape="line", start_ts=o.detection_ts, end_ts=None,
                        upper=o.upper, lower=o.lower, label=o.label, side=o.meta["side"],
                        touches=o.meta["touches"]))
    for o in view.objects["sweeps"]:
        # marker spans the swept level and the wick extreme (above it for buy side, below for sell side)
        upper, lower = max(o.meta["extreme"], o.upper), min(o.meta["extreme"], o.upper)
        out.append(_obj(o, view, type_="liquidity_sweep", shape="marker", start_ts=o.detection_ts,
                        end_ts=o.detection_ts, upper=upper, lower=lower, label=o.label,
                        side=o.meta["side"], level=o.upper, pool_swept=o.meta["pool_swept"],
                        swept_ids=o.meta["swept_ids"]))
    return out


def _premium_discount(view: SMCView) -> list[dict]:
    rng = view.dealing_range
    if rng is None or not rng.meta["valid"]:
        return []
    start = min(rng.meta["high_swing_ts"], rng.meta["low_swing_ts"])
    eq = rng.meta["equilibrium"]
    common = {"range_id": rng.id, "range_high": rng.upper, "range_low": rng.lower,
              "equilibrium_band": rng.meta["equilibrium_band"]}
    out = []
    for type_, upper, lower, shape, label in (("premium_zone", rng.upper, eq, "box", "Premium"),
                                               ("discount_zone", eq, rng.lower, "box", "Discount"),
                                               ("equilibrium", eq, eq, "line", "EQ")):
        d = _obj(rng, view, type_=type_, shape=shape, start_ts=start, end_ts=None, upper=upper, lower=lower,
                 label=label, **common)
        d["id"] = f"{rng.id}:{type_}"
        out.append(d)
    return out


def chart_objects(view: SMCView, *, since_ts: int | None = None, active_only: bool = False) -> list[dict]:
    """Drawing objects for ``view``. ``since_ts`` keeps objects whose span reaches it;
    ``active_only`` drops zones/levels that are no longer valid (markers and breaks are kept)."""
    objs = (_swings(view) + _structure(view) + _zones(view, "fvgs") + _zones(view, "order_blocks")
            + _liquidity(view) + _premium_discount(view))
    if since_ts is not None:
        objs = [o for o in objs if o["end_ts"] >= since_ts]
    if active_only:
        objs = [o for o in objs if o["shape"] == "marker" or o["type"] in ("bos", "choch")
                or o["metadata"].get("valid", True)]
    return objs
