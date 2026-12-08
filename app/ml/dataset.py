"""ML dataset = schema features at decision time t  +  label from (t, t+H]."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from app.features.pipeline import valid_mask
from app.features.schema import FeatureSchema
from app.ml.labels import CLASSES, SIGNAL_BY_LABEL, LabelConfig, make_labels


@dataclass
class MLDataset:
    X: pd.DataFrame              # schema feature_order, float64, positional index
    y: np.ndarray                # int labels (-1, 0, 1)
    timestamps: np.ndarray       # decision candle open time (ms)
    label_end_ms: np.ndarray     # open time of the last candle used by the label
    candles: pd.DataFrame        # base candles (for trading simulation)
    schema: FeatureSchema
    label_config: LabelConfig
    info: dict = field(default_factory=dict)

    def __len__(self) -> int:
        return len(self.y)

    @property
    def fingerprint(self) -> str:
        h = hashlib.sha256()
        h.update(np.ascontiguousarray(self.X.to_numpy(dtype="float64")).tobytes())
        h.update(np.ascontiguousarray(self.y.astype("int64")).tobytes())
        h.update(np.ascontiguousarray(self.timestamps).tobytes())
        h.update(self.schema.hash.encode())
        h.update(self.label_config.id.encode())
        return h.hexdigest()


def label_distribution(y: np.ndarray) -> dict:
    n = max(len(y), 1)
    return {SIGNAL_BY_LABEL[c]: {"count": int((y == c).sum()), "pct": round(float(100 * (y == c).sum() / n), 2)}
            for c in CLASSES}


def build_ml_dataset(
    feature_frame: pd.DataFrame,
    candles: pd.DataFrame,
    schema: FeatureSchema,
    label_config: LabelConfig,
) -> MLDataset:
    """Join features and labels on the decision timestamp; keep fully valid rows only."""
    if label_config.timeframe != schema.base_timeframe:
        raise ValueError("Label timeframe must equal the schema base timeframe.")
    candles = candles.sort_values("timestamp").reset_index(drop=True)
    labels = make_labels(candles, label_config)

    frame = feature_frame.merge(labels[["timestamp", "label", "label_end_ms"]], on="timestamp", how="left")
    feat_ok = valid_mask(frame, schema).to_numpy()
    label_ok = frame["label"].notna().to_numpy()
    keep = feat_ok & label_ok
    kept = frame.loc[keep].reset_index(drop=True)

    y = kept["label"].astype("int64").to_numpy()
    info = {
        "rows_total": int(len(frame)),
        "rows_used": int(keep.sum()),
        "dropped_invalid_features": int((~feat_ok).sum()),
        "dropped_undefined_label": int((feat_ok & ~label_ok).sum()),
        "first_decision": str(pd.Timestamp(int(kept["timestamp"].iloc[0]), unit="ms", tz="UTC")) if len(kept) else None,
        "last_decision": str(pd.Timestamp(int(kept["timestamp"].iloc[-1]), unit="ms", tz="UTC")) if len(kept) else None,
        "label_distribution": label_distribution(y),
    }
    return MLDataset(
        X=kept[schema.feature_order].astype("float64").reset_index(drop=True),
        y=y,
        timestamps=kept["timestamp"].to_numpy(dtype="int64"),
        label_end_ms=kept["label_end_ms"].to_numpy(dtype="int64"),
        candles=candles,
        schema=schema,
        label_config=label_config,
        info=info,
    )
