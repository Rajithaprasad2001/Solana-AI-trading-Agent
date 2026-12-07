import numpy as np
import pytest

from app.ml.splits import forward_folds, three_way_split

HOUR = 3_600_000
H = 6


def series(n, gaps=()):
    ts = np.arange(n, dtype="int64") * HOUR
    keep = np.ones(n, bool)
    for g in gaps:
        keep[g] = False
    ts = ts[keep]
    return ts, ts + H * HOUR


def test_three_way_chronological_disjoint_and_purged():
    ts, end = series(1000)
    s = three_way_split(ts, end, (0.6, 0.2, 0.2))
    tr, va, te, dev = s["train"], s["validation"], s["test"], s["development"]
    assert tr.max() < va.min() < te.min()
    assert not set(tr) & set(va) and not set(va) & set(te)
    assert (end[tr] < ts[600]).all() and (end[va] < ts[800]).all() and (end[dev] < ts[800]).all()
    assert s["purged_train"] == H and s["purged_validation"] == H
    assert list(te) == list(range(800, 1000))  # test untouched
    assert set(dev) == set(tr) | set(va) | set(range(600 - H, 600))  # dev only purged before test


def test_purge_is_time_based_with_gaps():
    ts, end = series(1000, gaps=range(595, 605))
    s = three_way_split(ts, end)
    val_start = ts[int(len(ts) * 0.6)]
    assert (end[s["train"]] < val_start).all()


def test_unsorted_timestamps_rejected():
    ts, end = series(100)
    with pytest.raises(ValueError):
        three_way_split(ts[::-1], end[::-1])


def test_cv_folds_forward_only_and_purged():
    ts, end = series(1200)
    folds = forward_folds(ts, end, candidate=np.arange(1000), n_folds=5, min_train_rows=10)
    assert len(folds) == 5
    prev_train = 0
    for f in folds:
        assert f.train.max() < f.test.min()                 # never train on the future
        assert (end[f.train] < ts[f.test[0]]).all()           # purged
        assert f.test.max() < 1000                            # stays inside candidate (development)
        assert len(f.train) > prev_train                      # expanding
        prev_train = len(f.train)
        assert (np.diff(f.test) == 1).all()                   # contiguous block, not shuffled


def test_walk_forward_by_time():
    ts, end = series(24 * 100)
    folds = forward_folds(ts, end, initial_train_ms=30 * 24 * HOUR, step_ms=10 * 24 * HOUR)
    assert len(folds) == 7
    tests = np.concatenate([f.test for f in folds])
    assert (np.diff(tests) == 1).all()                       # windows tile the OOS span in order
    for f in folds:
        assert (end[f.train] < ts[f.test[0]]).all()
        assert ts[f.test[-1]] - ts[f.test[0]] < 10 * 24 * HOUR


def test_rolling_window_option():
    ts, end = series(24 * 100)
    folds = forward_folds(ts, end, initial_train_ms=30 * 24 * HOUR, step_ms=10 * 24 * HOUR,
                          expanding=False, window_ms=20 * 24 * HOUR)
    for f in folds:
        assert ts[f.test[0]] - ts[f.train[0]] <= 20 * 24 * HOUR
