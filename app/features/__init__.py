"""Centralized feature engineering (Phase 4). See docs/FEATURES.md."""

from app.features.pipeline import (
    FeatureUnavailableError,
    build_feature_frame,
    compute_features,
    inference_row,
    missing_value_stats,
    training_matrix,
    valid_mask,
)
from app.features.schema import FeatureSchema, SchemaMismatchError, load_default_schema

__all__ = [
    "FeatureSchema",
    "FeatureUnavailableError",
    "SchemaMismatchError",
    "build_feature_frame",
    "compute_features",
    "inference_row",
    "load_default_schema",
    "missing_value_stats",
    "training_matrix",
    "valid_mask",
]
