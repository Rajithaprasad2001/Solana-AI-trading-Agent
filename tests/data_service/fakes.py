"""Deterministic in-memory OHLCV source for offline tests."""

from __future__ import annotations

import math

HOUR = 3_600_000


def make_candle(ts: int) -> list:
    """Valid candle whose values depend only on its timestamp."""
    base = 100 + 10 * math.sin(ts / (24 * HOUR))
    o = round(base, 4)
    c = round(base * 1.001, 4)
    return [ts, o, round(max(o, c) * 1.002, 4), round(min(o, c) * 0.998, 4), c, 1000.0 + (ts // HOUR) % 50]


class FakeSource:
    name = "fake"

    def __init__(self, start_ms: int, now_ms: int, step: int = HOUR, missing=(), max_page_size=1000):
        self.start_ms = start_ms
        self._now = now_ms
        self.step = step
        self.missing = set(missing)
        self.max_page_size = max_page_size
        self.calls: list[dict] = []
        self.overrides: dict[int, list] = {}

    def set_now(self, now_ms: int) -> None:
        self._now = now_ms

    def now_ms(self) -> int:
        return self._now

    def fetch_ohlcv(self, symbol, timeframe, since_ms, limit):
        self.calls.append({"symbol": symbol, "timeframe": timeframe, "since": since_ms, "limit": limit})
        ts = max(since_ms if since_ms is not None else self.start_ms, self.start_ms)
        ts = -(-ts // self.step) * self.step  # ceil to grid
        out = []
        # like Binance: includes the currently forming candle (ts <= now)
        while ts <= self._now and len(out) < limit:
            if ts not in self.missing:
                out.append(list(self.overrides.get(ts, make_candle(ts))))
            ts += self.step
        return out
