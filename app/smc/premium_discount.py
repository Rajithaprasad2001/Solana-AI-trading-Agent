"""Premium / discount - rules P1-P4 in docs/SMC_RULES.md.

P1 the dealing range is defined by the latest CONFIRMED swing high and the
   latest CONFIRMED swing low; it is updated whenever a new swing is confirmed
   (several swings confirmed on one candle give one update).
P2 equilibrium = (high + low) / 2; premium zone = [equilibrium, high];
   discount zone = [low, equilibrium].
P3 a range whose swing low is not below its swing high is invalid -> zone "undefined".
P4 a price is classified by its position (0% = range low, 100% = range high):
   above 100% "above_range", below 0% "below_range",
   |position - 50%| <= pd_equilibrium_band "equilibrium", above 50% "premium", else "discount".
"""

from __future__ import annotations

from app.smc.bars import Bars
from app.smc.config import SMCConfig
from app.smc.types import NEUTRAL, SMCObject, Transition, make_id


def detect_dealing_ranges(bars: Bars, highs: list[SMCObject], lows: list[SMCObject],
                          cfg: SMCConfig) -> list[SMCObject]:
    events = sorted([(s.confirm_index, 0, s) for s in highs] + [(s.confirm_index, 1, s) for s in lows],
                    key=lambda e: (e[0], e[1]))
    last_high = last_low = None
    out: list[SMCObject] = []
    i = 0
    while i < len(events):
        c = events[i][0]
        while i < len(events) and events[i][0] == c:
            _, kind, swing = events[i]
            if kind == 0:
                last_high = swing
            else:
                last_low = swing
            i += 1
        if last_high is None or last_low is None:
            continue
        high, low = last_high.upper, last_low.lower
        valid = high > low
        eq = (high + low) / 2.0
        ts = bars.close_ts(c)
        if out:
            out[-1].transitions.append(Transition(ts, "superseded", None))
        out.append(SMCObject(
            id=make_id(bars.symbol, bars.timeframe, "range", ts),
            type="dealing_range", symbol=bars.symbol, timeframe=bars.timeframe, direction=NEUTRAL,
            detection_ts=max(last_high.detection_ts, last_low.detection_ts), confirmation_ts=ts,
            upper=high, lower=low, initial_status="active", label="Dealing range",
            anchor_index=max(last_high.anchor_index, last_low.anchor_index), confirm_index=c,
            meta={"high_swing_id": last_high.id, "low_swing_id": last_low.id,
                  "high_swing_ts": last_high.detection_ts, "low_swing_ts": last_low.detection_ts, "valid": valid,
                  "equilibrium": eq if valid else None,
                  "premium_zone": [eq, high] if valid else None,
                  "discount_zone": [low, eq] if valid else None,
                  "equilibrium_band": cfg.pd_equilibrium_band,
                  "confirmation_delay_bars": c - max(last_high.anchor_index, last_low.anchor_index)},
        ))
    return out


def zone_of(price: float | None, rng: SMCObject | None, band: float) -> dict:
    """P4: where ``price`` sits in the dealing range."""
    if price is None or rng is None:
        return {"zone": "undefined", "position_pct": None, "reason": "no confirmed swing high and low yet"}
    high, low = rng.upper, rng.lower
    if not high > low:
        return {"zone": "undefined", "position_pct": None, "range_id": rng.id,
                "reason": "latest swing low is not below the latest swing high"}
    position = (price - low) / (high - low)
    if price > high:
        zone = "above_range"
    elif price < low:
        zone = "below_range"
    elif abs(position - 0.5) <= band:
        zone = "equilibrium"
    elif position > 0.5:
        zone = "premium"
    else:
        zone = "discount"
    return {"zone": zone, "position_pct": position * 100.0, "range_id": rng.id,
            "range_high": high, "range_low": low, "equilibrium": (high + low) / 2.0}
