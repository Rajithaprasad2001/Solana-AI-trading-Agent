"""Leak-free alignment of higher-timeframe (context) features onto base candles.

Timing model (all times are candle OPEN times, UTC ms):
- A base candle opened at t closes at t + base_step. Features for that row
  (and any prediction made from them) are computed at that close.
- A context candle opened at T is only known once it closes, at T + ctx_step.
- Base row t may therefore use context candle T only if
  T + ctx_step <= t + base_step. The latest such candle is taken.

If the latest closed context candle is older than ``max_staleness_bars``
context bars (missing context data), the context features are NaN instead
of silently reusing stale values.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from app.data.timeframes import timeframe_to_ms


def align_context(
    base_timestamps: pd.Series | np.ndarray,
    base_timeframe: str,
    context: pd.DataFrame,
    context_timeframe: str,
    *,
    max_staleness_bars: int = 1,
    include_source: bool = False,
) -> pd.DataFrame:
    """Return ``context`` feature columns aligned row-by-row to ``base_timestamps``."""
    base_step = timeframe_to_ms(base_timeframe)
    ctx_step = timeframe_to_ms(context_timeframe)
    if ctx_step <= base_step:
        raise ValueError("Context timeframe must be higher than the base timeframe.")
    if max_staleness_bars < 1:
        raise ValueError("max_staleness_bars must be >= 1")

    base_ts = np.asarray(base_timestamps, dtype="int64")
    left = pd.DataFrame({"_decision_ms": base_ts + base_step, "_row": np.arange(len(base_ts))})
    value_cols = [c for c in context.columns if c != "timestamp"]
    right = context[["timestamp", *value_cols]].copy()
    right["_available_ms"] = right["timestamp"].astype("int64") + ctx_step
    right = right.rename(columns={"timestamp": "_source_open_ms"}).sort_values("_available_ms")

    merged = pd.merge_asof(
        left.sort_values("_decision_ms"),
        right,
        left_on="_decision_ms",
        right_on="_available_ms",
        direction="backward",
        allow_exact_matches=True,  # closing at the same instant is known
        tolerance=max_staleness_bars * ctx_step - 1,
    ).sort_values("_row")

    out = merged[value_cols].reset_index(drop=True)
    if include_source:
        out["_source_open_ms"] = merged["_source_open_ms"].to_numpy()
    return out
