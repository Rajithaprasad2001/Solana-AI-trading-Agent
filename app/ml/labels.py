"""Trading labels: 1 = BUY, 0 = HOLD, -1 = SELL (single source of truth).

The label of the candle that closes at decision time t answers: "would a
trade entered at the next candle's open and closed at the close of candle
t + horizon have been profitable after fees and slippage?"

    BUY  if net long return  > min_edge
    SELL if net short return > min_edge
    HOLD otherwise (costs eat the move)

Labels use future prices by definition; they are targets only and never
features. A label is undefined (NaN) when the horizon runs past the data or
crosses a missing candle.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd

from app.data.timeframes import timeframe_to_ms
from app.ml.costs import CostModel

BUY, HOLD, SELL = 1, 0, -1
CLASSES = (SELL, HOLD, BUY)  # model class order everywhere (sorted)
SIGNAL_BY_LABEL = {BUY: "BUY", HOLD: "HOLD", SELL: "SELL"}


def label_to_signal(label) -> str:
    """Map a class label to BUY/HOLD/SELL; anything unknown -> HOLD."""
    try:
        as_int = int(label)
    except (TypeError, ValueError):
        return "HOLD"
    if as_int != label:
        return "HOLD"
    return SIGNAL_BY_LABEL.get(as_int, "HOLD")


@dataclass(frozen=True)
class LabelConfig:
    horizon_bars: int = 6
    timeframe: str = "1h"
    min_edge: float = 0.0          # extra net return required beyond costs
    costs: CostModel = field(default_factory=CostModel)

    def __post_init__(self) -> None:
        if self.horizon_bars < 1:
            raise ValueError("horizon_bars must be >= 1")
        timeframe_to_ms(self.timeframe)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["entry"] = "open of the candle after the decision candle"
        d["exit"] = f"close of the candle {self.horizon_bars} bars after the decision candle"
        return d

    @property
    def id(self) -> str:
        return hashlib.sha256(json.dumps(self.to_dict(), sort_keys=True).encode()).hexdigest()[:10]


def forward_trade_returns(candles: pd.DataFrame, cfg: LabelConfig) -> pd.DataFrame:
    """Per decision candle: entry/exit prices and net long/short returns.

    ``candles`` must be sorted by timestamp. Rows whose horizon is incomplete
    or crosses a gap get NaN.
    """
    step = timeframe_to_ms(cfg.timeframe)
    h = cfg.horizon_bars
    ts = candles["timestamp"].to_numpy(dtype="int64")
    opens = candles["open"].to_numpy(dtype="float64")
    closes = candles["close"].to_numpy(dtype="float64")
    n = len(ts)

    entry_open = np.full(n, np.nan)
    exit_close = np.full(n, np.nan)
    if n > h:
        entry_open[: n - h] = opens[1 : n - h + 1]
        exit_close[: n - h] = closes[h:]
        # the h candles after t must be exactly the next h grid slots
        contiguous = np.zeros(n, dtype=bool)
        contiguous[: n - h] = (ts[h:] - ts[: n - h]) == h * step
        entry_open[~contiguous] = np.nan
        exit_close[~contiguous] = np.nan

    return pd.DataFrame({
        "timestamp": ts,
        "entry_open": entry_open,
        "exit_close": exit_close,
        "label_end_ms": ts + h * step,
        "long_return": cfg.costs.long_return(entry_open, exit_close),
        "short_return": cfg.costs.short_return(entry_open, exit_close),
    })


def make_labels(candles: pd.DataFrame, cfg: LabelConfig) -> pd.DataFrame:
    """``forward_trade_returns`` plus a ``label`` column (float: NaN = undefined)."""
    out = forward_trade_returns(candles, cfg)
    label = np.where(out["long_return"] > cfg.min_edge, BUY,
                     np.where(out["short_return"] > cfg.min_edge, SELL, HOLD)).astype("float64")
    label[np.isnan(out["long_return"].to_numpy())] = np.nan
    out["label"] = label
    return out
