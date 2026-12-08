"""ML input for the signal engine: probabilities from a registered research-candidate model.

The model is loaded through ``ModelRegistry`` (file hash and feature-schema id
are checked), read-only. Nothing here trains, promotes or deploys a model, and
the legacy ``ai/sol_model.joblib`` is never used.

Training-period guard: a prediction for a candle inside the model's training
period is in-sample (the model has seen its outcome). Such predictions are
marked ``out_of_sample=False``; the engine treats them as unavailable unless
``ml_allow_in_sample`` is set.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from app.data.timeframes import timeframe_to_ms
from app.features.pipeline import valid_mask
from app.features.schema import FeatureSchema
from app.ml.labels import CLASSES, SELL, HOLD, BUY
from app.ml.models import proba_in_class_order
from app.ml.registry import ModelRegistry
from app.signals.types import MLPrediction

PROB_COLUMNS = ("p_sell", "p_hold", "p_buy")
# predict_proba differs in the last bits (~1e-16) with batch size and thread order (parallel tree
# averaging). Rounding makes a candle's probabilities identical however they are computed.
PROB_DECIMALS = 12


def select_default_candidate(registry: ModelRegistry, schema: FeatureSchema) -> str:
    """Pre-stated rule: the candidate with the highest VALIDATION balanced accuracy (the protocol's own
    model-quality metric; ties: lower validation log loss, then earlier registration). Test-block results
    and trading returns play no part in the choice."""
    rows = []
    for i, e in enumerate(registry.index()):
        if e.get("status") != "candidate" or e.get("feature_schema_id") != schema.id:
            continue
        cls = registry.metadata(e["model_id"])["validation_metrics"]["classification"]
        rows.append((-(cls.get("balanced_accuracy") or 0.0), cls.get("log_loss") or np.inf, i, e["model_id"]))
    if not rows:
        raise LookupError(f"no candidate model for feature schema {schema.id} in {registry.root}")
    return min(rows)[3]


def model_card(meta: dict) -> dict:
    """The model fields every signal carries."""
    lc = meta.get("label_config") or {}
    step = timeframe_to_ms(lc.get("timeframe", "1h"))
    last_train = meta.get("training_range", {}).get("last")
    train_end = None
    if last_train:
        # the last training row's label looks horizon_bars candles ahead: everything up to its end was seen
        train_end = int(pd.Timestamp(last_train).value // 1_000_000) + int(lc.get("horizon_bars", 0)) * step + step
    return {"model_id": meta["model_id"], "model_version": meta.get("model_version"),
            "algorithm": meta.get("algorithm"), "status": meta.get("status"), "research_only": True,
            "feature_schema_id": meta.get("feature_schema_id"),
            "confidence_threshold": meta.get("confidence_threshold"),
            "dataset_fingerprint": meta.get("dataset_fingerprint"),
            "training_seen_until_ts": train_end,
            "selection_eligible": (meta.get("selection") or {}).get("eligible"),
            "note": "Research candidate: no proven edge (Phase 5). Not deployed; not a trading model."}


class RegistryMLSource:
    """Batch / single-row probabilities from a registered model, keyed by decision candle open time."""

    def __init__(self, registry: ModelRegistry, model_id: str, schema: FeatureSchema) -> None:
        self.schema = schema
        self.model, meta = registry.load(model_id, schema)
        self.info = model_card(meta)

    def predict_frame(self, frame: pd.DataFrame) -> pd.DataFrame:
        """``timestamp`` + p_sell/p_hold/p_buy for every row whose features are all valid."""
        ok = valid_mask(frame, self.schema).to_numpy()
        rows = frame.loc[ok]
        out = pd.DataFrame({"timestamp": rows["timestamp"].to_numpy(dtype="int64")})
        if len(rows):
            proba = proba_in_class_order(self.model, rows[self.schema.feature_order].astype("float64"))
            for col, cls in zip(PROB_COLUMNS, (SELL, HOLD, BUY)):
                out[col] = np.round(proba[:, CLASSES.index(cls)], PROB_DECIMALS)
        else:
            for col in PROB_COLUMNS:
                out[col] = pd.Series(dtype="float64")
        return out

    def prediction(self, row: dict, candle_open_ts: int) -> MLPrediction:
        return make_prediction(row, self.info, candle_open_ts)


def make_prediction(probs: dict, card: dict, candle_open_ts: int) -> MLPrediction:
    seen = card.get("training_seen_until_ts")
    oos = seen is None or int(candle_open_ts) >= int(seen)
    return MLPrediction(float(probs["p_sell"]), float(probs["p_hold"]), float(probs["p_buy"]), card, oos)
