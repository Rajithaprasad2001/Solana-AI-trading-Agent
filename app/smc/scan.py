"""Forward scans used to build object lifecycles.

They look only at candles AFTER an object's confirmation, in time order, and
stop at the first terminal event, so each recorded transition depends only on
candles closed by its own timestamp. Chunks grow geometrically: most objects
resolve within a few dozen bars, a few need long scans.
"""

from __future__ import annotations

from collections.abc import Callable

import numpy as np


def first_true(mask: Callable[[int, int], np.ndarray], start: int, stop: int, first_chunk: int = 32) -> int:
    """Smallest i in [start, stop) where ``mask(a, b)[i - a]`` is True; -1 if none."""
    a, size = start, first_chunk
    while a < stop:
        b = min(stop, a + size)
        hit = mask(a, b)
        if hit.any():
            return a + int(np.argmax(hit))
        a, size = b, size * 2
    return -1


def penetration_path(
    src: np.ndarray, start: int, stop: int, entry: float, full: float, *, downward: bool,
    first_chunk: int = 32,
) -> list[tuple[int, float]]:
    """Running penetration of a zone, from ``entry`` (0) to ``full`` (1).

    Returns ``[(index, fraction)]`` for every bar where the deepest penetration so
    far reaches a new maximum, ending at the first bar that reaches 1.0.
    ``downward=True``: zone below price (bullish FVG / OB), depth = entry - src.
    """
    span = abs(full - entry)
    if span <= 0:
        raise ValueError("zone has no height")
    out: list[tuple[int, float]] = []
    best = 0.0
    a, size = start, first_chunk
    while a < stop:
        b = min(stop, a + size)
        part = src[a:b]
        depth = (entry - part) if downward else (part - entry)
        frac = np.clip(depth / span, 0.0, 1.0)
        run = np.maximum(np.maximum.accumulate(frac), best)
        prev = np.empty_like(run)
        prev[0] = best
        prev[1:] = run[:-1]
        for r in np.flatnonzero(run > prev):
            out.append((a + int(r), float(run[r])))
            if run[r] >= 1.0:
                return out
        best = float(run[-1])
        a, size = b, size * 2
    return out


def window_stop(created: int, max_age: int | None, n: int) -> int:
    """Exclusive end of the tracking window [created + 1, created + max_age]."""
    last = n - 1
    return last + 1 if max_age is None else min(last, created + max_age) + 1


def expires_at(created: int, max_age: int | None, n: int) -> int | None:
    """Bar at whose close an object that is still alive expires (None if not within the data)."""
    if max_age is None or created + max_age > n - 1:
        return None
    return created + max_age
