"""Order Blocks - rules O1-O7 in docs/SMC_RULES.md.

An order block exists ONLY where a structure break (BOS or CHoCH) happened;
opposite-coloured candles elsewhere are never order blocks.

For a bullish break at bar k of the swing high at bar p (bearish mirrors it):
O1 the leg p+1 .. k must be one contiguous segment.
O2 m = the last bar with the lowest low in p+1 .. k (origin of the move).
O3 the OB candle j = the last bearish candle (close < open) in p+1 .. m;
   none -> no order block.
O4 zone: "candle_to_extreme" (default) = [low[m], high[j]]; "candle" = [low[j], high[j]].
O5 displacement = (close[k] - upper) / ATR[k] must be >= ob_min_displacement_atr;
   optional: a same-direction FVG confirmed within j+2 .. k (ob_require_fvg).
O6 confirmed at the close of the break candle k (delay k - j bars).
O7 lifecycle from k+1: any trade into the zone -> "mitigated" (with depth %);
   close below the zone -> "invalidated" (terminal); alive after ob_max_age_bars -> "expired".
Strength (0-100, descriptive, not a probability) = 100 x weighted sum of
   displacement min(disp/3, 1) x 0.4, FVG in the leg x 0.2,
   break-candle volume ratio min(vr/2, 1) x 0.2, liquidity sweep in j .. k x 0.2.
"""

from __future__ import annotations

import bisect

import numpy as np

from app.smc.bars import Bars
from app.smc.config import SMCConfig
from app.smc.scan import expires_at, first_true, penetration_path, window_stop
from app.smc.types import BULLISH, SMCObject, Transition, make_id

STRENGTH_WEIGHTS = {"displacement": 0.4, "fvg": 0.2, "volume": 0.2, "liquidity_sweep": 0.2}


def _lifecycle(bars: Bars, cfg: SMCConfig, k: int, direction: str, lower: float, upper: float) -> list[Transition]:
    stop = window_stop(k, cfg.ob_max_age_bars, bars.n)
    c = bars.close
    if direction == BULLISH:
        inv = first_true(lambda a, b: c[a:b] < lower, k + 1, stop)
        path = penetration_path(bars.low, k + 1, inv + 1 if inv >= 0 else stop, entry=upper, full=lower, downward=True)
    else:
        inv = first_true(lambda a, b: c[a:b] > upper, k + 1, stop)
        path = penetration_path(bars.high, k + 1, inv + 1 if inv >= 0 else stop, entry=lower, full=upper, downward=False)
    out = [Transition(bars.close_ts(i), "mitigated", frac * 100.0) for i, frac in path]
    if inv >= 0:
        out.append(Transition(bars.close_ts(inv), "invalidated", None))
    else:
        exp = expires_at(k, cfg.ob_max_age_bars, bars.n)
        if exp is not None:
            out.append(Transition(bars.close_ts(exp), "expired", None))
    return out


def _any_in(sorted_idx: list[int], lo: int, hi: int) -> bool:
    i = bisect.bisect_left(sorted_idx, lo)
    return i < len(sorted_idx) and sorted_idx[i] <= hi


def detect_order_blocks(bars: Bars, breaks: list[SMCObject], swings_by_id: dict[str, SMCObject],
                        fvgs: list[SMCObject], sweeps: list[SMCObject], cfg: SMCConfig) -> list[SMCObject]:
    fvg_at = {d: sorted(f.confirm_index for f in fvgs if f.direction == d) for d in ("bullish", "bearish")}
    sweep_at = {d: sorted(s.confirm_index for s in sweeps if s.direction == d) for d in ("bullish", "bearish")}
    out: list[SMCObject] = []
    for brk in breaks:
        swing = swings_by_id[brk.meta["swing_id"]]
        p, k = swing.anchor_index, brk.confirm_index
        bull = brk.direction == BULLISH
        if bars.seg[p] != bars.seg[k] or k <= p:          # O1
            continue
        lo, hi = p + 1, k
        if bull:                                          # O2 / O3
            seg_vals = bars.low[lo:hi + 1]
            m = lo + seg_vals.size - 1 - int(np.argmin(seg_vals[::-1]))
            opposite = np.flatnonzero(bars.close[lo:m + 1] < bars.open[lo:m + 1])
        else:
            seg_vals = bars.high[lo:hi + 1]
            m = lo + seg_vals.size - 1 - int(np.argmax(seg_vals[::-1]))
            opposite = np.flatnonzero(bars.close[lo:m + 1] > bars.open[lo:m + 1])
        if opposite.size == 0:
            continue
        j = lo + int(opposite[-1])
        extreme = cfg.ob_zone == "candle_to_extreme"     # O4
        if bull:
            upper, lower = float(bars.high[j]), float(bars.low[m] if extreme else bars.low[j])
            distance = bars.close[k] - upper
        else:
            lower, upper = float(bars.low[j]), float(bars.high[m] if extreme else bars.high[j])
            distance = lower - bars.close[k]
        if not upper > lower:
            continue
        atr = float(bars.atr[k])
        displacement = distance / atr if np.isfinite(atr) and atr > 0 else float("nan")
        if cfg.ob_min_displacement_atr > 0 and not displacement >= cfg.ob_min_displacement_atr:  # O5
            continue
        has_fvg = _any_in(fvg_at[brk.direction], j + 2, k)
        if cfg.ob_require_fvg and not has_fvg:
            continue
        swept = _any_in(sweep_at[brk.direction], j, k)
        vr = float(bars.volume_ratio[k])
        components = {
            "displacement": min(max(displacement, 0.0) / 3.0, 1.0) if np.isfinite(displacement) else 0.0,
            "fvg": 1.0 if has_fvg else 0.0,
            "volume": min(vr / 2.0, 1.0) if np.isfinite(vr) else 0.0,
            "liquidity_sweep": 1.0 if swept else 0.0,
        }
        strength = 100.0 * sum(STRENGTH_WEIGHTS[name] * value for name, value in components.items())
        out.append(SMCObject(
            id=make_id(bars.symbol, bars.timeframe, "ob", brk.direction, int(bars.ts[j]), int(bars.ts[k])),
            type="order_block", symbol=bars.symbol, timeframe=bars.timeframe, direction=brk.direction,
            detection_ts=int(bars.ts[j]), confirmation_ts=bars.close_ts(k),
            upper=upper, lower=lower, initial_status="active",
            label="Bullish OB" if bull else "Bearish OB",
            transitions=_lifecycle(bars, cfg, k, brk.direction, lower, upper),
            anchor_index=j, confirm_index=k,
            meta={"break_id": brk.id, "break_type": brk.label, "swing_id": swing.id,
                  "ob_candle_ts": int(bars.ts[j]), "extreme_ts": int(bars.ts[m]), "zone_rule": cfg.ob_zone,
                  "displacement_atr": displacement if np.isfinite(displacement) else None,
                  "strength": strength, "strength_components": components,
                  "strength_weights": STRENGTH_WEIGHTS, "max_age_bars": cfg.ob_max_age_bars,
                  "confirmation_delay_bars": k - j},
        ))
    out.sort(key=lambda o: (o.confirm_index, o.id))
    return out
