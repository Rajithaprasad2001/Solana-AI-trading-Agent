"""Validated candle arrays shared by all SMC detectors.

Reuses the platform's single implementations: candle validation
(app.data.validation), ATR and volume ratio (app.features.indicators) and the
convergence warm-up rule (app.features.warmup). Nothing here re-implements an
indicator.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from app.data.timeframes import timeframe_to_ms
from app.data.validation import validate_candles
from app.features import indicators
from app.features.warmup import wilder_bars
from app.smc.config import SMCConfig


@dataclass(frozen=True)
class Bars:
    symbol: str
    timeframe: str
    step: int                 # timeframe in ms
    ts: np.ndarray            # candle OPEN times (int64 ms)
    close_times: np.ndarray   # ts + step
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    body_low: np.ndarray      # min(open, close)
    body_high: np.ndarray     # max(open, close)
    seg: np.ndarray           # contiguous-segment id (increments after every missing candle)
    atr: np.ndarray           # Wilder ATR per segment, NaN during warm-up
    volume_ratio: np.ndarray  # volume / SMA(volume), per segment
    atr_warmup_bars: int

    @property
    def n(self) -> int:
        return int(self.ts.size)

    def close_ts(self, i: int) -> int:
        return int(self.close_times[i])

    def last_index_closed_by(self, t: int) -> int:
        """Index of the last candle whose close is <= t (-1 if none)."""
        return int(np.searchsorted(self.close_times, t, side="right")) - 1

    def index_of_close(self, t: int) -> int:
        i = int(np.searchsorted(self.close_times, t))
        if i >= self.n or self.close_times[i] != t:
            raise KeyError(f"no candle closes at {t}")
        return i


def normalize_timeframe(timeframe: str) -> str:
    """Accept '1D' for the daily timeframe; everything else must be a supported key."""
    tf = "1d" if timeframe == "1D" else timeframe
    timeframe_to_ms(tf)  # raises on unsupported values
    return tf


def _per_segment(values: list[np.ndarray], seg: np.ndarray, fn) -> np.ndarray:
    out = np.full(seg.size, np.nan)
    if seg.size == 0:
        return out
    starts = np.r_[0, np.flatnonzero(np.diff(seg)) + 1]
    ends = np.r_[starts[1:], seg.size]
    for a, b in zip(starts, ends):
        out[a:b] = fn(*(pd.Series(v[a:b]) for v in values)).to_numpy(dtype="float64")
    return out


def prepare_bars(candles: pd.DataFrame, symbol: str, timeframe: str, cfg: SMCConfig,
                 now_ms: int | None = None) -> Bars:
    """Validate (corrupt data raises), then build the arrays used by every detector.

    With ``now_ms``, candles that have not closed by then are dropped (the
    platform cache stores closed candles only; this guards direct callers).
    """
    timeframe = normalize_timeframe(timeframe)
    df, _ = validate_candles(candles, timeframe, symbol=symbol, now_ms=now_ms)
    step = timeframe_to_ms(timeframe)
    ts = df["timestamp"].to_numpy(dtype="int64")
    o, h, lo, c, v = (df[col].to_numpy(dtype="float64") for col in ("open", "high", "low", "close", "volume"))

    seg = np.zeros(ts.size, dtype="int64")
    if ts.size > 1:
        seg[1:] = np.cumsum(np.diff(ts) != step)

    warmup = wilder_bars(cfg.atr_period, cfg.atr_warmup_tolerance)
    atr = _per_segment([h, lo, c], seg, lambda hh, ll, cc: indicators.atr(hh, ll, cc, cfg.atr_period))
    if ts.size:
        starts = np.r_[0, np.flatnonzero(np.diff(seg)) + 1]
        position = np.arange(ts.size) - np.repeat(starts, np.diff(np.r_[starts, ts.size]))
        atr[position < warmup] = np.nan
    vr = _per_segment([v], seg, lambda vv: indicators.volume_ratio(vv, cfg.ob_volume_window))

    return Bars(
        symbol=symbol, timeframe=timeframe, step=step, ts=ts, close_times=ts + step,
        open=o, high=h, low=lo, close=c, volume=v,
        body_low=np.minimum(o, c), body_high=np.maximum(o, c),
        seg=seg, atr=atr, volume_ratio=vr, atr_warmup_bars=warmup,
    )
