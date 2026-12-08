"""Stop-loss engine: where a position is protected, and whether that stop is acceptable.

Methods (BUY shown; SELL mirrors: highs instead of lows, buffer added):

    signal       the signal's own stop, validated independently (default)
    atr          entry - atr_stop_multiple x ATR
    swing        latest confirmed swing low below entry - structure_buffer_atr x ATR
    structure    the low that defends the latest bullish BOS/CHoCH: the lowest confirmed swing
                 low between the broken swing and the break (else the latest swing low before
                 the break) - buffer. Requires the latest break to be bullish.
    order_block  the most recent still-valid bullish order block below entry: its lower edge
                 (where a close would invalidate it) - buffer

Structural levels come from an SMC view (``app.smc``) as of the decision
time, so only confirmed objects are used. A level that was already invalidated
or breached is rejected (``invalid_structure_level``).

Rounding: a stop is rounded AWAY from entry to the tick size, so it stays
beyond the level it protects; the position size is computed from the rounded stop.

A stop may only be tightened. ``tighten_stop`` refuses any move that widens
the risk (``stop_widening_forbidden``): stops are never moved farther away to
accommodate a losing position.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.risk.config import RiskConfig
from app.risk.money import ZERO, D, RiskInputError, ceil_to, floor_to, s
from app.risk.sizing import BUY, SELL, check_side


@dataclass(frozen=True)
class StopLevel:
    method: str
    price: Decimal                      # rounded to the tick, away from entry
    raw_price: Decimal
    reference: dict                     # the level it protects (object id, price, ...)
    reason: str

    def to_dict(self) -> dict:
        return {"method": self.method, "price": s(self.price), "raw_price": s(self.raw_price),
                "reference": self.reference, "reason": self.reason}


def round_stop(side: str, stop: Decimal, tick: Decimal) -> Decimal:
    return floor_to(stop, tick) if side == BUY else ceil_to(stop, tick)


def _need_atr(atr) -> Decimal:
    if atr is None:
        raise RiskInputError("atr_unavailable", "this stop method needs the ATR at decision time")
    a = D(atr, "atr")
    if a <= 0:
        raise RiskInputError("atr_unavailable", f"ATR must be > 0, got {a}")
    return a


def _level(view, side: str, entry: Decimal, price, ref: dict, buffer: Decimal, method: str, reason: str,
           tick: Decimal) -> StopLevel:
    level = D(price, "structure level")
    last = D(view.last_close, "last close") if view.last_close is not None else entry
    protective = (level < entry and level < last) if side == BUY else (level > entry and level > last)
    if not protective:
        raise RiskInputError("invalid_structure_level",
                             f"{method} level {level} is not beyond entry {entry} / last close {last}: already breached")
    raw = level - buffer if side == BUY else level + buffer
    if raw <= 0:
        raise RiskInputError("invalid_structure_level", f"{method} stop {raw} is not a positive price")
    return StopLevel(method, round_stop(side, raw, tick), raw, ref, reason)


def atr_stop(side: str, entry, atr, multiple, tick) -> StopLevel:
    check_side(side)
    entry, a, m = D(entry, "entry"), _need_atr(atr), D(multiple, "atr multiple")
    raw = entry - m * a if side == BUY else entry + m * a
    if raw <= 0:
        raise RiskInputError("invalid_stop_loss", f"ATR stop {raw} is not a positive price")
    return StopLevel("atr", round_stop(side, raw, D(tick)), raw, {"atr": s(a), "multiple": s(m)},
                     f"{m} x ATR {a} from entry {entry}")


def _swings(view, side: str):
    kind = "swing_low" if side == BUY else "swing_high"
    return [o for o in view.objects.get("swings", []) if o.type == kind]


def swing_stop(side: str, entry, view, cfg: RiskConfig, tick) -> StopLevel:
    check_side(side)
    entry, a = D(entry, "entry"), _need_atr(view.atr)
    cands = [o for o in _swings(view, side) if (o.upper < entry if side == BUY else o.upper > entry)]
    if not cands:
        raise RiskInputError("invalid_structure_level", f"no confirmed swing {'low below' if side == BUY else 'high above'}"
                                                         f" entry {entry}")
    sw = cands[-1]                                  # objects are in confirmation order
    return _level(view, side, entry, sw.upper, {"id": sw.id, "price": sw.upper, "label": sw.label},
                  cfg.structure_buffer_atr * a, "swing", f"latest confirmed {sw.type} {sw.upper}", D(tick))


def structure_stop(side: str, entry, view, cfg: RiskConfig, tick) -> StopLevel:
    check_side(side)
    entry, a = D(entry, "entry"), _need_atr(view.atr)
    brk = view.last_break
    want = "bullish" if side == BUY else "bearish"
    if brk is None or brk.direction != want:
        raise RiskInputError("invalid_structure_level",
                             f"latest structure break is {getattr(brk, 'direction', None)}, a {side} needs {want}")
    lo_ts, hi_ts = brk.meta.get("swing_ts"), brk.detection_ts
    swings = _swings(view, side)
    leg = [o for o in swings if lo_ts is not None and lo_ts <= o.detection_ts <= hi_ts]
    if leg:
        sw = min(leg, key=lambda o: o.upper) if side == BUY else max(leg, key=lambda o: o.upper)
        how = "extreme of the leg that broke structure"
    else:
        before = [o for o in swings if o.detection_ts < hi_ts]
        if not before:
            raise RiskInputError("invalid_structure_level", f"no swing defends break {brk.id}")
        sw, how = before[-1], "latest swing before the break"
    return _level(view, side, entry, sw.upper,
                  {"id": sw.id, "price": sw.upper, "break_id": brk.id, "break": brk.label},
                  cfg.structure_buffer_atr * a, "structure", f"{how} ({brk.label} {brk.id})", D(tick))


def order_block_stop(side: str, entry, view, cfg: RiskConfig, tick) -> StopLevel:
    check_side(side)
    entry, a = D(entry, "entry"), _need_atr(view.atr)
    want = "bullish" if side == BUY else "bearish"
    obs = [o for o in view.objects.get("order_blocks", []) if o.direction == want]
    alive = [o for o in obs if o.valid_at(view.as_of_ts)
             and (o.lower < entry if side == BUY else o.upper > entry)]
    if not alive:
        dead = [o.id for o in obs if not o.valid_at(view.as_of_ts)][-3:]
        raise RiskInputError("invalid_structure_level",
                             f"no valid {want} order block {'below' if side == BUY else 'above'} entry {entry}"
                             + (f" (invalidated/expired: {dead})" if dead else ""))
    ob = alive[-1]
    edge = ob.lower if side == BUY else ob.upper
    return _level(view, side, entry, edge, {"id": ob.id, "zone": [ob.lower, ob.upper],
                                            "status": ob.status_at(view.as_of_ts)},
                  cfg.structure_buffer_atr * a, "order_block",
                  f"{ob.label} invalidation edge {edge} ({ob.status_at(view.as_of_ts)})", D(tick))


def stop_from_view(method: str, side: str, entry, view, cfg: RiskConfig, tick, atr=None) -> StopLevel:
    """Stop by a configured method. ``atr`` overrides the view's ATR for the ATR method."""
    if method == "atr":
        return atr_stop(side, entry, atr if atr is not None else getattr(view, "atr", None),
                        cfg.atr_stop_multiple, tick)
    if view is None:
        raise RiskInputError("stop_method_unavailable", f"stop method {method!r} needs an SMC view")
    return {"swing": swing_stop, "structure": structure_stop, "order_block": order_block_stop}[method](
        side, entry, view, cfg, tick)


def validate_stop(side: str, entry, stop, cfg: RiskConfig, *, market_price=None, atr=None,
                  reference_entry=None) -> list[tuple[str, str]]:
    """Problems with a stop, as (reason code, detail). Never adjusts the stop.

    ``reference_entry`` (the signal's entry reference) decides the side check;
    ``market_price`` the breach check; ``entry`` (the expected entry) the distance limits."""
    entry, issues = D(entry, "entry"), []
    ref = entry if reference_entry is None else D(reference_entry, "reference entry")
    if stop is None:
        return [("missing_stop_loss", "no stop loss: a position is never sized without one")]
    stop = D(stop, "stop")
    if stop <= 0:
        return [("invalid_stop_loss", f"stop {stop} must be > 0")]
    if (side == BUY and not stop < ref) or (side == SELL and not stop > ref):
        return [("invalid_stop_loss", f"{side} stop {stop} is on the wrong side of entry {ref}")]
    if market_price is not None:
        m = D(market_price, "market price")
        if (side == BUY and m <= stop) or (side == SELL and m >= stop):
            return [("stop_already_breached", f"market price {m} is already beyond the stop {stop}")]
    if (side == BUY and not stop < entry) or (side == SELL and not stop > entry):
        return [("invalid_stop_loss", f"{side} stop {stop} is on the wrong side of entry {entry}")]
    dist = abs(entry - stop)
    pct = dist / entry
    if pct < cfg.min_stop_pct:
        issues.append(("stop_too_tight", f"stop distance {pct:.4%} < min {cfg.min_stop_pct:.4%} of entry"))
    if pct > cfg.max_stop_pct:
        issues.append(("stop_too_wide", f"stop distance {pct:.4%} > max {cfg.max_stop_pct:.4%} of entry"))
    if atr is not None:
        a = D(atr, "atr")
        if a > 0:
            if dist / a > cfg.max_stop_atr:
                issues.append(("stop_too_wide", f"stop distance {dist / a:.2f} ATR > max {cfg.max_stop_atr} ATR"))
            if dist / a < cfg.min_stop_atr:
                issues.append(("stop_too_tight", f"stop distance {dist / a:.2f} ATR < min {cfg.min_stop_atr} ATR"))
    return issues


def tighten_stop(side: str, current_stop, new_stop, *, market_price, tick=None) -> Decimal:
    """Move a stop toward the market (less risk). Widening is refused, never silently clamped."""
    check_side(side)
    cur, new, m = D(current_stop, "current stop"), D(new_stop, "new stop"), D(market_price, "market price")
    if tick is not None:
        new = round_stop(side, new, D(tick))
    if new <= ZERO:
        raise RiskInputError("invalid_stop_loss", f"stop {new} must be > 0")
    if (side == BUY and new < cur) or (side == SELL and new > cur):
        raise RiskInputError("stop_widening_forbidden",
                             f"moving the {side} stop from {cur} to {new} increases risk: stops are never widened")
    if (side == BUY and not new < m) or (side == SELL and not new > m):
        raise RiskInputError("invalid_stop_loss", f"new stop {new} is not on the protective side of price {m}")
    return new
