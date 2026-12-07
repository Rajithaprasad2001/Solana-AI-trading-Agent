"""Swing (pivot) detection - rules S1-S5 in docs/SMC_RULES.md.

S1 swing high at bar i: high[i] >  every high of the `left` bars before it, and
                        high[i] >= every high of the `right` bars after it.
   swing low  at bar i: low[i]  <  every low of the `left` bars before it, and
                        low[i]  <= every low of the `right` bars after it.
   (Ties resolve to the left-most bar, deterministically.)
S2 bars i-left .. i+right must lie in one contiguous segment (no missing candle).
S3 a swing is confirmed at the CLOSE of bar i+right (delay = `right` bars) and is
   never visible earlier.
S4 labels: HH if above the previous swing high, else LH; LL if below the
   previous swing low, else HL. HH/HL are bullish, LH/LL bearish, the first
   swing of each kind is neutral (no label).
S5 tentative swings (last `right` bars) are reported only in live snapshots,
   with status "unconfirmed", and are never used by any other rule.
"""

from __future__ import annotations

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from app.smc.bars import Bars
from app.smc.config import SMCConfig
from app.smc.types import BEARISH, BULLISH, NEUTRAL, SMCObject, make_id


def pivot_indices(values: np.ndarray, seg: np.ndarray, left: int, right: int, *, highs: bool) -> np.ndarray:
    """Bar indices that satisfy S1 + S2 (vectorised)."""
    n = values.size
    if n < left + right + 1:
        return np.empty(0, dtype="int64")
    idx = np.arange(left, n - right)
    left_windows = sliding_window_view(values, left)    # row k = values[k : k+left]
    right_windows = sliding_window_view(values, right)  # row k = values[k : k+right]
    v = values[idx]
    if highs:
        ok = (v > left_windows.max(axis=1)[idx - left]) & (v >= right_windows.max(axis=1)[idx + 1])
    else:
        ok = (v < left_windows.min(axis=1)[idx - left]) & (v <= right_windows.min(axis=1)[idx + 1])
    ok &= seg[idx - left] == seg[idx + right]
    return idx[ok]


def _build(bars: Bars, cfg: SMCConfig, idx: np.ndarray, kind: str) -> list[SMCObject]:
    prices = bars.high if kind == "high" else bars.low
    out: list[SMCObject] = []
    previous = None
    for i in idx:
        i = int(i)
        price = float(prices[i])
        if previous is None:
            label, direction = None, NEUTRAL
        elif kind == "high":
            label = "HH" if price > previous else "LH"
            direction = BULLISH if label == "HH" else BEARISH
        else:
            label = "LL" if price < previous else "HL"
            direction = BEARISH if label == "LL" else BULLISH
        c = i + cfg.swing_right
        out.append(SMCObject(
            id=make_id(bars.symbol, bars.timeframe, f"swing_{kind}", int(bars.ts[i])),
            type=f"swing_{kind}", symbol=bars.symbol, timeframe=bars.timeframe, direction=direction,
            detection_ts=int(bars.ts[i]), confirmation_ts=bars.close_ts(c),
            upper=price, lower=price, initial_status="confirmed", label=label,
            anchor_index=i, confirm_index=c,
            meta={"kind": kind, "previous_price": previous, "left": cfg.swing_left,
                  "right": cfg.swing_right, "confirmation_delay_bars": cfg.swing_right},
        ))
        previous = price
    return out


def detect_swings(bars: Bars, cfg: SMCConfig) -> tuple[list[SMCObject], list[SMCObject]]:
    """Confirmed swing highs and lows, each list in confirmation order."""
    hi = pivot_indices(bars.high, bars.seg, cfg.swing_left, cfg.swing_right, highs=True)
    lo = pivot_indices(bars.low, bars.seg, cfg.swing_left, cfg.swing_right, highs=False)
    return _build(bars, cfg, hi, "high"), _build(bars, cfg, lo, "low")


def tentative_swings(bars: Bars, cfg: SMCConfig, j: int) -> list[dict]:
    """S5: pivot candidates among the last `right` bars up to j that are NOT confirmable yet."""
    left, right = cfg.swing_left, cfg.swing_right
    out: list[dict] = []
    for i in range(max(left, j - right + 1), j + 1):
        if bars.seg[i - left] != bars.seg[j]:
            continue
        for kind, values in (("high", bars.high), ("low", bars.low)):
            v = values[i]
            before = values[i - left:i]
            after = values[i + 1:j + 1]
            if kind == "high":
                ok = v > before.max() and (after.size == 0 or v >= after.max())
            else:
                ok = v < before.min() and (after.size == 0 or v <= after.min())
            if ok:
                out.append({
                    "type": f"swing_{kind}", "status": "unconfirmed", "price_level": float(v),
                    "detection_ts": int(bars.ts[i]), "bars_seen_after": j - i,
                    "confirmable_at": int(bars.ts[i]) + (right + 1) * bars.step,
                    "note": "candidate only; becomes a swing if no bar breaks it before confirmable_at",
                })
    return out
