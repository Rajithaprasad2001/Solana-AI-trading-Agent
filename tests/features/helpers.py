"""Synthetic, internally consistent candle series for feature tests."""

from __future__ import annotations

import numpy as np
import pandas as pd

from app.data.timeframes import timeframe_to_ms

T0 = 1_735_689_600_000  # 2025-01-01T00:00:00Z (aligned to 1d)


def make_candles(n: int, timeframe: str = "1h", seed: int = 0, start_ms: int = T0, price: float = 100.0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    step = timeframe_to_ms(timeframe)
    close = price * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    open_ = np.r_[price, close[:-1]][:n]
    high = np.maximum(open_, close) * (1 + rng.uniform(0, 0.006, n))
    low = np.minimum(open_, close) * (1 - rng.uniform(0, 0.006, n))
    volume = rng.lognormal(8, 0.5, n)
    return pd.DataFrame({
        "timestamp": start_ms + step * np.arange(n, dtype="int64"),
        "open": open_, "high": high, "low": low, "close": close, "volume": volume,
    })


def resample(base: pd.DataFrame, base_tf: str, target_tf: str) -> pd.DataFrame:
    """Aggregate complete groups only (like an exchange's closed HTF candles)."""
    step = timeframe_to_ms(target_tf)
    ratio = step // timeframe_to_ms(base_tf)
    key = base["timestamp"] // step * step
    agg = base.groupby(key).agg(
        open=("open", "first"), high=("high", "max"), low=("low", "min"),
        close=("close", "last"), volume=("volume", "sum"), n=("open", "size"),
    )
    agg = agg[agg["n"] == ratio].drop(columns="n").reset_index(names="timestamp")
    return agg


def make_multi(n_hours: int, seed: int = 0) -> tuple[pd.DataFrame, dict[str, pd.DataFrame]]:
    base = make_candles(n_hours, "1h", seed)
    return base, {"4h": resample(base, "1h", "4h"), "1d": resample(base, "1h", "1d")}


def known_at(ctx: pd.DataFrame, tf: str, decision_ms: int) -> pd.DataFrame:
    """Context candles closed by ``decision_ms``."""
    return ctx[ctx["timestamp"] + timeframe_to_ms(tf) <= decision_ms]


def assert_frames_equal_nan(a: pd.DataFrame, b: pd.DataFrame, cols, atol=0.0):
    av, bv = a[cols].to_numpy(float), b[cols].to_numpy(float)
    assert av.shape == bv.shape
    both_nan = np.isnan(av) & np.isnan(bv)
    assert (np.isnan(av) == np.isnan(bv)).all(), "NaN pattern differs"
    diff = np.where(both_nan, 0.0, np.abs(av - bv))
    assert diff.max(initial=0.0) <= atol, f"max diff {diff.max()}"
