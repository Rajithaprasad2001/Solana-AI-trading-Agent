"""Leakage-safe chronological train/test split (audit fix C7).

The target at row i is built from Close[i + horizon], so the labels of the
last ``horizon`` training rows would be computed from prices inside the
test period. Those rows are purged from the training set.
"""

from __future__ import annotations

import pandas as pd

TARGET_HORIZON = 6  # bars; must match the shift used to build the target


def purged_chronological_split(
    X: pd.DataFrame,
    y: pd.Series,
    test_size: float = 0.20,
    horizon: int = TARGET_HORIZON,
):
    """Split rows in time order; drop the last ``horizon`` training rows.

    Rows must already be sorted chronologically.

    Returns (X_train, X_test, y_train, y_test).
    """
    if not 0 < test_size < 1:
        raise ValueError("test_size must be between 0 and 1.")
    if horizon < 0:
        raise ValueError("horizon must be >= 0.")
    if len(X) != len(y):
        raise ValueError("X and y must have the same length.")

    split_index = int(len(X) * (1 - test_size))
    train_end = split_index - horizon

    if train_end <= 0 or split_index >= len(X):
        raise ValueError("Not enough rows for a purged split.")

    X_train = X.iloc[:train_end].copy()
    y_train = y.iloc[:train_end].copy()
    X_test = X.iloc[split_index:].copy()
    y_test = y.iloc[split_index:].copy()

    return X_train, X_test, y_train, y_test
