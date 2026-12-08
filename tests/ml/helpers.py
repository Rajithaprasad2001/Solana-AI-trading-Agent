"""Synthetic datasets for ML tests: pure noise, or a planted momentum edge."""

from __future__ import annotations

import numpy as np
import pandas as pd

from app.features.pipeline import build_feature_frame
from app.features.schema import FeatureSchema, build_schema_dict
from app.ml.dataset import build_ml_dataset
from app.ml.labels import LabelConfig
from tests.features.helpers import T0

HOUR = 3_600_000


def base_only_schema() -> FeatureSchema:
    data = build_schema_dict(context={"timeframes": [], "features": [], "max_staleness_bars": 1})
    return FeatureSchema(data)


def ar_candles(n: int, phi: float, seed: int = 0, vol: float = 0.01) -> pd.DataFrame:
    """Hourly candles whose returns follow AR(1) with coefficient ``phi``."""
    rng = np.random.default_rng(seed)
    eps = rng.normal(0, vol, n)
    r = np.zeros(n)
    for i in range(1, n):
        r[i] = phi * r[i - 1] + eps[i]
    close = 50 * np.exp(np.cumsum(r))
    open_ = np.r_[close[0], close[:-1]]
    wick = rng.uniform(0, 0.002, (2, n))
    return pd.DataFrame({
        "timestamp": T0 + HOUR * np.arange(n, dtype="int64"),
        "open": open_,
        "high": np.maximum(open_, close) * (1 + wick[0]),
        "low": np.minimum(open_, close) * (1 - wick[1]),
        "close": close,
        "volume": rng.lognormal(8, 0.3, n),
    })


def make_dataset(n: int = 4200, phi: float = 0.0, seed: int = 0, label_config: LabelConfig | None = None):
    schema = base_only_schema()
    candles = ar_candles(n, phi, seed)
    frame = build_feature_frame(candles, schema, {})
    return build_ml_dataset(frame, candles, schema, label_config or LabelConfig())


FAST_GRIDS = {
    "logreg": [{"C": 0.1, "class_weight": None}, {"C": 0.1, "class_weight": "balanced"}],
    "random_forest": [{"n_estimators": 60, "max_depth": 6, "min_samples_leaf": 20, "class_weight": None}],
    "xgboost": [{"n_estimators": 80, "max_depth": 3, "learning_rate": 0.1, "class_weight": None}],
}
