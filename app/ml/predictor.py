"""Schema-checked predictions from a registered model (NOT wired to trading)."""

from __future__ import annotations

import numpy as np
import pandas as pd

from app.features.schema import FeatureSchema
from app.ml.labels import CLASSES, SIGNAL_BY_LABEL
from app.ml.models import proba_in_class_order
from app.ml.registry import ModelRegistry


class ModelPredictor:
    def __init__(self, registry: ModelRegistry, model_id: str, schema: FeatureSchema) -> None:
        self.schema = schema
        self.model, self.metadata = registry.load(model_id, schema)
        self.threshold = float(self.metadata.get("confidence_threshold", 1.0))

    def predict_proba(self, X: pd.DataFrame) -> np.ndarray:
        self.schema.validate_columns(X.columns)
        values = X.to_numpy(dtype="float64")
        if not np.isfinite(values).all():
            raise ValueError("Model input contains NaN/inf.")
        return proba_in_class_order(self.model, X)

    def signal(self, X_row: pd.DataFrame) -> dict:
        if len(X_row) != 1:
            raise ValueError("signal() expects exactly one row")
        proba = self.predict_proba(X_row)[0]
        k = int(np.argmax(proba))
        label = CLASSES[k]
        trade = label != 0 and proba[k] >= self.threshold
        return {
            "model_id": self.metadata["model_id"],
            "predicted": SIGNAL_BY_LABEL[label],
            "signal": SIGNAL_BY_LABEL[label] if trade else "HOLD",
            "confidence": float(proba[k]),
            "threshold": self.threshold,
            "probabilities": {SIGNAL_BY_LABEL[c]: float(proba[i]) for i, c in enumerate(CLASSES)},
        }
