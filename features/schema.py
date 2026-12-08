"""Shared feature-schema helpers (audit fix C1).

Training, backtesting and live inference must agree on feature *names*.
The canonical convention is lowercase, whitespace-stripped column names.
"""

from __future__ import annotations

from typing import Iterable, Sequence

import pandas as pd


def normalize_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Return a copy of ``df`` with column names stripped and lowercased.

    Raises ValueError if two columns collapse to the same name
    (e.g. "Close" and "close"), since picking one silently would be a bug.
    """
    new_columns = [str(column).strip().lower() for column in df.columns]

    duplicates = sorted({c for c in new_columns if new_columns.count(c) > 1})
    if duplicates:
        raise ValueError(
            f"Columns collide after normalization: {duplicates}"
        )

    out = df.copy()
    out.columns = new_columns
    return out


def model_feature_names(model) -> list[str]:
    """Feature names a fitted model expects, in normalized form and order."""
    names = getattr(model, "feature_names_in_", None)
    if names is None:
        raise ValueError(
            "Model has no feature_names_in_; cannot verify its feature schema."
        )
    return [str(name).strip().lower() for name in names]


def select_features(df: pd.DataFrame, feature_names: Sequence[str]) -> pd.DataFrame:
    """Select ``feature_names`` (in that order) from a normalized frame.

    Missing features raise instead of being filled with zeros.
    """
    missing = [name for name in feature_names if name not in df.columns]
    if missing:
        raise ValueError(f"Missing features: {missing}")
    return df[list(feature_names)].copy()


def assert_same_schema(expected: Iterable[str], actual: Iterable[str]) -> None:
    expected, actual = list(expected), list(actual)
    if expected != actual:
        raise ValueError(
            f"Feature schema mismatch.\nexpected={expected}\nactual={actual}"
        )
