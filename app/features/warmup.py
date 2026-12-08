"""Warm-up lengths: how many leading bars must be discarded per feature.

Rolling windows need ``window - 1`` previous bars (plus their input's own
warm-up). Recursive smoothers (EMA, Wilder) never forget their seed
completely; the seed's weight after k bars is (1 - alpha)^k. A value is
treated as converged once that weight is below ``tolerance``.
"""

from __future__ import annotations

import math


def converge_bars(alpha: float, tolerance: float) -> int:
    if not 0 < alpha <= 1 or not 0 < tolerance < 1:
        raise ValueError("alpha must be in (0, 1] and tolerance in (0, 1)")
    if alpha == 1:
        return 0
    return math.ceil(math.log(tolerance) / math.log(1.0 - alpha))


def ema_bars(span: int, tolerance: float) -> int:
    return converge_bars(2.0 / (span + 1.0), tolerance)


def wilder_bars(period: int, tolerance: float) -> int:
    return converge_bars(1.0 / period, tolerance)
