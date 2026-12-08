"""Legacy feature set ("v0") for the existing ai/sol_model.joblib.

Reproduces the old live_feed.create_features output exactly, but built from
the central indicator implementations, so the platform keeps a single copy
of every indicator. It includes raw-price / raw-volume columns because the
legacy model was trained on them; new models use the ``sol_ta`` schema.

Remove once a schema-based model replaces sol_model.joblib (Phase 5).
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from app.features import indicators as ind

LEGACY_FEATURE_COLUMNS = [
    "return_1h", "return_3h", "return_6h", "return_24h",
    "ema_9", "ema_21", "ema_50",
    "rsi_14",
    "macd", "macd_signal", "macd_histogram",
    "bb_high", "bb_low", "bb_middle", "bb_width",
    "atr_14",
    "volume_change", "volume_ma_20", "volume_ratio",
    "volatility_24h",
    "price_vs_ema9", "price_vs_ema21", "price_vs_ema50",
]

LEGACY_OUTPUT_COLUMNS = ["Datetime", "Open", "High", "Low", "Close", "Volume", *LEGACY_FEATURE_COLUMNS]


def legacy_features(df: pd.DataFrame) -> pd.DataFrame:
    """Input: Open, High, Low, Close, Volume, Datetime (consecutive closed candles)."""
    o, h, l, c, v = (df[k] for k in ("Open", "High", "Low", "Close", "Volume"))
    out = df[["Datetime", "Open", "High", "Low", "Close", "Volume"]].copy()

    for n in (1, 3, 6, 24):
        out[f"return_{n}h"] = ind.pct_return(c, n)
    emas = {s: ind.ema(c, s) for s in (9, 21, 50)}
    for s, e in emas.items():
        out[f"ema_{s}"] = e
    out["rsi_14"] = ind.rsi(c, 14, zero_loss_value=None)
    m = ind.macd(c, 12, 26, 9)
    out["macd"], out["macd_signal"], out["macd_histogram"] = m["macd"], m["signal"], m["hist"]
    bb = ind.bollinger(c, 20, 2.0, ddof=1)
    out["bb_middle"], out["bb_high"], out["bb_low"] = bb["middle"], bb["upper"], bb["lower"]
    out["bb_width"] = (bb["upper"] - bb["lower"]) / bb["middle"]
    out["atr_14"] = ind.atr(h, l, c, 14, method="sma")
    out["volume_change"] = ind.pct_return(v, 1)
    out["volume_ma_20"] = ind.sma(v, 20)
    out["volume_ratio"] = v / out["volume_ma_20"]
    out["volatility_24h"] = ind.rolling_std(out["return_1h"], 24)
    for s, e in emas.items():
        out[f"price_vs_ema{s}"] = c / e - 1

    out = out.replace([np.inf, -np.inf], np.nan)
    out = out.dropna(subset=LEGACY_FEATURE_COLUMNS)
    return out[LEGACY_OUTPUT_COLUMNS]
