"""Fair Value Gaps - rules F1-F5 in docs/SMC_RULES.md.

Candles a = i-2, b = i-1, c = i (one contiguous segment):
F1 bullish FVG: low[c] > high[a] and close[b] > high[a]; zone [high[a], low[c]].
   bearish FVG: high[c] < low[a] and close[b] < low[a]; zone [high[c], low[a]].
F2 size filter: upper - lower >= fvg_min_size_atr * ATR[c] (skipped while ATR is
   in warm-up, i.e. no FVG is reported then, unless the filter is 0).
F3 confirmed at the close of c (delay 1 bar after the anchor candle b).
F4 mitigation % = deepest penetration since confirmation / gap size, using wicks
   (or bodies). 0 < % < 100 -> partially_mitigated; 100 -> fully_mitigated
   (terminal, gap no longer valid).
F5 a gap still alive after fvg_max_age_bars bars -> expired (terminal).
"""

from __future__ import annotations

import numpy as np

from app.smc.bars import Bars
from app.smc.config import SMCConfig
from app.smc.scan import expires_at, penetration_path, window_stop
from app.smc.types import BEARISH, BULLISH, SMCObject, Transition, make_id


def _lifecycle(bars: Bars, cfg: SMCConfig, c: int, direction: str, lower: float, upper: float) -> list[Transition]:
    stop = window_stop(c, cfg.fvg_max_age_bars, bars.n)
    wick = cfg.fvg_mitigation_source == "wick"
    if direction == BULLISH:
        src = bars.low if wick else bars.body_low
        path = penetration_path(src, c + 1, stop, entry=upper, full=lower, downward=True)
    else:
        src = bars.high if wick else bars.body_high
        path = penetration_path(src, c + 1, stop, entry=lower, full=upper, downward=False)
    out = [Transition(bars.close_ts(i), "fully_mitigated" if frac >= 1.0 else "partially_mitigated", frac * 100.0)
           for i, frac in path]
    if not out or out[-1].status != "fully_mitigated":
        exp = expires_at(c, cfg.fvg_max_age_bars, bars.n)
        if exp is not None:
            out.append(Transition(bars.close_ts(exp), "expired", None))
    return out


def detect_fvgs(bars: Bars, cfg: SMCConfig) -> list[SMCObject]:
    if bars.n < 3:
        return []
    h, lo, cl = bars.high, bars.low, bars.close
    i = np.arange(2, bars.n)
    a, b = i - 2, i - 1
    same = bars.seg[a] == bars.seg[i]
    masks = {
        BULLISH: same & (lo[i] > h[a]) & (cl[b] > h[a]),
        BEARISH: same & (h[i] < lo[a]) & (cl[b] < lo[a]),
    }
    out: list[SMCObject] = []
    for direction, mask in masks.items():
        for c in i[mask]:
            c = int(c)
            if direction == BULLISH:
                lower, upper = float(h[c - 2]), float(lo[c])
            else:
                lower, upper = float(h[c]), float(lo[c - 2])
            size = upper - lower
            atr = float(bars.atr[c])
            min_size = cfg.fvg_min_size_atr * atr if cfg.fvg_min_size_atr > 0 else 0.0
            if cfg.fvg_min_size_atr > 0 and not (np.isfinite(atr) and size >= min_size):
                continue
            mid = (upper + lower) / 2.0
            out.append(SMCObject(
                id=make_id(bars.symbol, bars.timeframe, "fvg", direction, int(bars.ts[c - 1])),
                type="fvg", symbol=bars.symbol, timeframe=bars.timeframe, direction=direction,
                detection_ts=int(bars.ts[c - 1]), confirmation_ts=bars.close_ts(c),
                upper=upper, lower=lower, initial_status="active",
                label="Bullish FVG" if direction == BULLISH else "Bearish FVG",
                transitions=_lifecycle(bars, cfg, c, direction, lower, upper),
                anchor_index=c - 1, confirm_index=c,
                meta={"size": size, "size_pct": size / mid * 100.0,
                      "min_size": min_size, "atr": atr if np.isfinite(atr) else None,
                      "candle_ts": [int(bars.ts[c - 2]), int(bars.ts[c - 1]), int(bars.ts[c])],
                      "mitigation_source": cfg.fvg_mitigation_source,
                      "max_age_bars": cfg.fvg_max_age_bars, "confirmation_delay_bars": 1},
            ))
    out.sort(key=lambda o: o.confirm_index)
    return out
