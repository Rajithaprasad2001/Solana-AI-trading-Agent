"""Reproducible experiments on pinned snapshots: same snapshot -> identical results, outputs never overwritten."""

import json

import numpy as np
import pytest

from app.data.service import MarketDataService
from app.data.snapshot import SnapshotMarketData, create_snapshot
from app.data.store import ParquetCandleStore
from app.ml.runner import compare_results, publish, reproduce, resolve_snapshot, run_experiment
from tests.ml.helpers import HOUR, ar_candles, base_only_schema
from tests.ml.test_experiment import fast_cfg

pytestmark = pytest.mark.slow
SYMBOL = "SOL/USDT"


class Clock:
    name = "fake"

    def __init__(self, now):
        self.now = now

    def now_ms(self):
        return self.now


def write_cache(store, candles):
    ts = candles["timestamp"]
    store.write(candles, "fake", SYMBOL, "1h", {"symbol": SYMBOL, "timeframe": "1h", "rows": len(candles),
                                                 "first_timestamp": int(ts.iloc[0]), "last_timestamp": int(ts.iloc[-1])})


@pytest.fixture(scope="module")
def setup(tmp_path_factory):
    root = tmp_path_factory.mktemp("repro")
    full = ar_candles(4600, phi=0.2, seed=3)
    store = ParquetCandleStore(root / "cache")
    write_cache(store, full.iloc[:4200])
    data = MarketDataService(Clock(int(full["timestamp"].iloc[4199]) + HOUR), store)
    return root, full, store, data


def test_same_snapshot_reproduces_exactly_after_cache_growth(setup):
    root, full, store, data = setup
    schema = base_only_schema()
    snap = resolve_snapshot(data, SYMBOL, schema)               # unpinned: end = close of the last cached candle
    assert snap.end_ms == int(full["timestamp"].iloc[4199]) + HOUR
    view = SnapshotMarketData(data, snap)
    _, first, out1 = run_experiment(view, SYMBOL, schema=schema, experiment_config=fast_cfg(),
                                    out_root=root / "runs", run_id="a")
    assert json.loads((out1 / "snapshot.json").read_text())["fingerprint"] == snap.fingerprint
    assert first["data_snapshot"]["snapshot_id"] == snap.snapshot_id

    # the cache grows by 400 newer candles; the pinned run must not change
    write_cache(store, full)
    data.source.now = int(full["timestamp"].iloc[-1]) + HOUR
    summary = reproduce(SnapshotMarketData(data, snap), SYMBOL, first, schema=schema,
                        experiment_config=fast_cfg(), out_root=root / "runs")
    assert summary["reproduced"], summary["first_differences"]
    assert summary["differences"] == 0

    # an unpinned run now sees the new candles: different dataset, detected as such
    newer = resolve_snapshot(data, SYMBOL, schema)
    assert newer.fingerprint != snap.fingerprint
    stale = reproduce(SnapshotMarketData(data, newer), SYMBOL, first, schema=schema,
                      experiment_config=fast_cfg(), out_root=root / "runs")
    assert stale == {**stale, "reproduced": False, "stage": "dataset"}


def test_dataset_never_uses_candles_after_the_end(setup):
    root, full, store, data = setup
    end = int(full["timestamp"].iloc[3000])                      # candles 0..2999 closed by end
    snap = create_snapshot(data, SYMBOL, ["1h"], end)
    from app.ml.runner import build_snapshot_dataset
    ds = build_snapshot_dataset(SnapshotMarketData(data, snap), SYMBOL, base_only_schema())
    assert int(ds.candles["timestamp"].max()) + HOUR <= end
    assert int(ds.label_end_ms.max()) + HOUR <= end              # every label horizon closes by end


def test_outputs_are_never_overwritten(setup, tmp_path):
    root, full, store, data = setup
    run_dir = root / "runs" / "a"
    with pytest.raises(FileExistsError):
        run_experiment(SnapshotMarketData(data, resolve_snapshot(data, SYMBOL, base_only_schema())), SYMBOL,
                       schema=base_only_schema(), experiment_config=fast_cfg(), out_root=root / "runs", run_id="a")
    reports = tmp_path / "reports"
    published = publish(run_dir, "phaseX", report_dir=reports)
    assert all(p.exists() for p in published)
    with pytest.raises(FileExistsError, match="refusing to overwrite"):
        publish(run_dir, "phaseX", report_dir=reports)


def test_compare_results_reports_every_difference():
    ref = {"run_id": "x", "a": {"b": [1.0, 2.0], "c": "s"}, "models": {"m": {"registry": 1, "v": 0.5}}}
    assert compare_results(ref, {**ref, "run_id": "y", "models": {"m": {"registry": 2, "v": 0.5}}}) == []
    diffs = compare_results(ref, {**ref, "a": {"b": [1.0, 2.0000001], "c": "t"}})
    assert [d["path"] for d in diffs] == ["a.b[1]", "a.c"]
    assert compare_results(ref, {**ref, "a": {"b": [1.0, 2.0000001], "c": "s"}}, rel_tol=1e-6) == []
    assert compare_results({"k": np.float64(1.5)}, {"k": 1.5}) == []
