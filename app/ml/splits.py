"""Chronological, purged splits. Nothing is ever shuffled.

Purging is time-based, so it stays correct when rows are missing (warm-up,
gaps): a row may be used to train/select for a later block only if its label
window ends strictly before that block's first decision candle:

    label_end_ms(row) < first timestamp of the next block

Folds only ever train on the past ("forward chaining"). Because no training
row comes after its evaluation block, no embargo is required.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Split:
    name: str
    train: np.ndarray   # positional indices
    test: np.ndarray

    def describe(self, timestamps: np.ndarray) -> dict:
        def rng(idx):
            if len(idx) == 0:
                return None
            return [int(timestamps[idx[0]]), int(timestamps[idx[-1]])]
        return {"name": self.name, "train_rows": int(len(self.train)), "test_rows": int(len(self.test)),
                "train_range_ms": rng(self.train), "test_range_ms": rng(self.test)}


def _check_sorted(timestamps: np.ndarray) -> np.ndarray:
    ts = np.asarray(timestamps, dtype="int64")
    if ts.size and not (np.diff(ts) > 0).all():
        raise ValueError("timestamps must be strictly increasing (chronological, unique)")
    return ts


def purge_before(indices: np.ndarray, label_end_ms: np.ndarray, boundary_ms: int) -> np.ndarray:
    """Keep only rows whose label ends strictly before ``boundary_ms``."""
    return indices[label_end_ms[indices] < boundary_ms]


def three_way_split(
    timestamps: np.ndarray,
    label_end_ms: np.ndarray,
    fractions: tuple[float, float, float] = (0.6, 0.2, 0.2),
) -> dict:
    """Train / validation / untouched test by row fraction, with purging.

    Returns a dict of positional index arrays: train, validation, development
    (train+validation for the final refit) and test, plus purge counts.
    """
    ts = _check_sorted(timestamps)
    label_end = np.asarray(label_end_ms, dtype="int64")
    if not np.isclose(sum(fractions), 1.0) or min(fractions) <= 0:
        raise ValueError("fractions must be positive and sum to 1")
    n = len(ts)
    b1 = int(n * fractions[0])
    b2 = int(n * (fractions[0] + fractions[1]))
    if not 0 < b1 < b2 < n:
        raise ValueError("Not enough rows for a three-way split.")

    idx = np.arange(n)
    train_all, val_all, test = idx[:b1], idx[b1:b2], idx[b2:]
    train = purge_before(train_all, label_end, ts[b1])
    # every development row (train or validation) must end before the test block
    train = purge_before(train, label_end, ts[b2])
    validation = purge_before(val_all, label_end, ts[b2])
    development = purge_before(idx[:b2], label_end, ts[b2])
    return {
        "train": train,
        "validation": validation,
        "development": development,
        "test": test,
        "purged_train": int(len(train_all) - len(train)),
        "purged_validation": int(len(val_all) - len(validation)),
        "purged_development": int(b2 - len(development)),
    }


def forward_folds(
    timestamps: np.ndarray,
    label_end_ms: np.ndarray,
    *,
    candidate: np.ndarray | None = None,
    n_folds: int | None = None,
    initial_train_ms: int | None = None,
    step_ms: int | None = None,
    min_train_rows: int = 200,
    expanding: bool = True,
    window_ms: int | None = None,
) -> list[Split]:
    """Forward-chaining folds over ``candidate`` rows (default: all rows).

    Either ``n_folds`` (purged time-series CV: the candidate span is cut into
    n_folds + 1 equal-row blocks; fold k trains on blocks <= k and tests on
    block k + 1) or ``initial_train_ms`` + ``step_ms`` (walk-forward by time).
    Training rows are always purged before the test block.
    """
    ts = _check_sorted(timestamps)
    label_end = np.asarray(label_end_ms, dtype="int64")
    rows = np.arange(len(ts)) if candidate is None else np.asarray(candidate, dtype="int64")
    if len(rows) == 0:
        return []
    folds: list[Split] = []

    if n_folds is not None:
        blocks = np.array_split(rows, n_folds + 1)
        for k in range(1, n_folds + 1):
            test = blocks[k]
            if len(test) == 0:
                continue
            past = np.concatenate(blocks[:k])
            train = purge_before(past, label_end, ts[test[0]])
            if not expanding and window_ms is not None:
                train = train[ts[train] >= ts[test[0]] - window_ms]
            if len(train) >= min_train_rows:
                folds.append(Split(f"cv{k}", train, test))
        return folds

    if initial_train_ms is None or step_ms is None:
        raise ValueError("Give n_folds, or initial_train_ms and step_ms.")
    start = ts[rows[0]] + initial_train_ms
    k = 0
    while start <= ts[rows[-1]]:
        end = start + step_ms
        test = rows[(ts[rows] >= start) & (ts[rows] < end)]
        if len(test):
            past = rows[ts[rows] < start]
            train = purge_before(past, label_end, ts[test[0]])
            if not expanding and window_ms is not None:
                train = train[ts[train] >= start - window_ms]
            if len(train) >= min_train_rows:
                k += 1
                folds.append(Split(f"wf{k}", train, test))
        start = end
    return folds
