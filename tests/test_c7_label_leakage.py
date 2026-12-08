"""C7: no training label may be computed from test-period prices."""

import os
import subprocess
import sys

import joblib
import numpy as np
import pandas as pd
import pytest

from ai.splits import TARGET_HORIZON, purged_chronological_split


def _frame(n):
    X = pd.DataFrame({"f": np.arange(n, dtype=float)})
    y = pd.Series(np.zeros(n, dtype=int))
    return X, y


def test_purge_gap_covers_label_horizon():
    X, y = _frame(1000)
    X_train, X_test, _, _ = purged_chronological_split(X, y, 0.2, horizon=6)

    last_train = X_train.index.max()
    first_test = X_test.index.min()

    # label of row i uses price at row i + horizon -> must be before test
    assert last_train + 6 < first_test
    assert len(X_test) == 200
    assert len(X_train) == 800 - 6


def test_split_is_chronological_and_disjoint():
    X, y = _frame(500)
    X_train, X_test, y_train, y_test = purged_chronological_split(X, y)

    assert X_train.index.is_monotonic_increasing
    assert X_test.index.is_monotonic_increasing
    assert set(X_train.index).isdisjoint(X_test.index)
    assert list(y_train.index) == list(X_train.index)


def test_no_train_label_sees_test_prices():
    """Build the real target formula and check its look-ahead window."""
    n = 300
    close = pd.Series(100 + np.cumsum(np.ones(n)))
    future_index = pd.Series(np.arange(n)) + TARGET_HORIZON  # row whose price sets the label
    X = pd.DataFrame({"close": close})
    y = (close.shift(-TARGET_HORIZON) / close - 1 > 0.005).astype(int)

    X_train, X_test, _, _ = purged_chronological_split(X, y)

    assert future_index.loc[X_train.index].max() < X_test.index.min()


def test_horizon_matches_target_shift():
    source = open("legacy/features/indicators.py").read()
    assert f'shift(-{TARGET_HORIZON})' in source


@pytest.mark.parametrize("bad", [0, 1, -0.1])
def test_invalid_test_size(bad):
    X, y = _frame(100)
    with pytest.raises(ValueError):
        purged_chronological_split(X, y, test_size=bad)


def test_training_scripts_use_purged_split():
    for path in ("ai/train.py", "ai/model.py"):
        assert "purged_chronological_split(" in open(path).read(), path


@pytest.mark.slow
def test_train_script_end_to_end(tmp_path):
    """Run ai/train.py for real, writing to a temp model file."""
    out = tmp_path / "model.joblib"
    env = {**os.environ, "MODEL_OUTPUT": str(out)}

    proc = subprocess.run(
        [sys.executable, "ai/train.py"],
        env=env, capture_output=True, text=True, timeout=600,
    )

    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]
    assert f"Purged rows (horizon): {TARGET_HORIZON}" in proc.stdout

    model = joblib.load(out)
    names = list(model.feature_names_in_)
    assert names == [n.lower() for n in names]
    assert sorted(model.classes_.tolist()) == [-1, 0, 1]
