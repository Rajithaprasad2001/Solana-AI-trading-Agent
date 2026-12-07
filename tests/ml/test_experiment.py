"""End-to-end experiment on synthetic data: power, honesty and test-set isolation."""

import numpy as np
import pytest

from app.ml.dataset import build_ml_dataset
from app.ml.experiment import Experiment, ExperimentConfig
from app.ml.registry import ModelRegistry
from tests.ml.helpers import FAST_GRIDS, base_only_schema, make_dataset

pytestmark = pytest.mark.slow


def fast_cfg(**kw):
    return ExperimentConfig(grids=FAST_GRIDS, cv_folds=3, cv_min_positive_folds=2, wf_initial_days=60,
                            wf_step_days=30, permutation_repeats=1, min_val_trades=10, **kw)


@pytest.fixture(scope="module")
def noise():
    ds = make_dataset(n=4200, phi=0.0, seed=1)
    return ds, Experiment(ds, fast_cfg()).run()


@pytest.fixture(scope="module")
def planted():
    ds = make_dataset(n=4200, phi=0.45, seed=2)
    return ds, Experiment(ds, fast_cfg()).run()


def test_dataset_has_no_missing_values_and_is_chronological(noise):
    ds, _ = noise
    assert np.isfinite(ds.X.to_numpy()).all()
    assert (np.diff(ds.timestamps) > 0).all()
    assert list(ds.X.columns) == ds.schema.feature_order
    assert "label" not in ds.X.columns and not any("future" in c for c in ds.X.columns)


def test_results_structure(noise):
    _, res = noise
    for key in ("dataset", "splits", "baselines", "models", "selection", "walk_forward", "cv_folds"):
        assert key in res
    for algo in ("logreg", "random_forest", "xgboost"):
        r = res["models"][algo]
        for key in ("best_params", "confidence_threshold", "validation", "cv", "test", "importance", "selection"):
            assert key in r
        assert r["test"]["classification"]["confusion_matrix"]["labels"] == ["SELL", "HOLD", "BUY"]
    assert res["baselines"]["always_hold"]["test"]["trading"]["trades"] == 0
    for algo, w in res["walk_forward"]["models"].items():
        names = [p["period"] for p in w["periods"]]
        assert names == ["before_validation", "validation_period", "test_period"], algo
        growth = np.prod([1 + p["net_return"] for p in w["periods"]])
        assert growth - 1 == pytest.approx(w["all"]["trading"]["total_return"], abs=1e-5), algo
        assert w["profitable_windows"] + w["losing_windows"] <= len(w["windows"])


def test_noise_has_no_proven_edge(noise):
    """On a random walk the pipeline must not certify an edge."""
    _, res = noise
    for algo, r in res["models"].items():
        t = r["test"]["trading"]
        ci = t["expectancy_ci95"]
        assert t["trades"] == 0 or ci is None or ci[0] <= 0, algo  # CI includes zero (or below)


def test_planted_edge_is_detected(planted):
    """With real momentum in the data, at least one model is eligible and profitable out of sample."""
    _, res = planted
    assert res["selection"]["selected"] is not None
    best = res["models"][res["selection"]["selected"]]["test"]["trading"]
    assert best["trades"] > 10 and best["total_return"] > 0


def test_test_block_does_not_influence_any_choice():
    """Perturbing every candle in the test period leaves all selection outputs unchanged."""
    ds = make_dataset(n=4200, phi=0.2, seed=3)
    res_a = Experiment(ds, fast_cfg(algorithms=("logreg",))).run()

    from app.ml.splits import three_way_split
    split = three_way_split(ds.timestamps, ds.label_end_ms, (0.6, 0.2, 0.2))
    test_start = ds.timestamps[split["test"][0]]
    candles = ds.candles.copy()
    late = candles["timestamp"] >= test_start
    rng = np.random.default_rng(0)
    shock = np.exp(np.cumsum(rng.normal(0, 0.02, late.sum())))
    for col in ("open", "high", "low", "close"):
        candles.loc[late, col] *= shock
    from app.features.pipeline import build_feature_frame
    frame = build_feature_frame(candles, ds.schema, {})
    ds_b = build_ml_dataset(frame, candles, ds.schema, ds.label_config)
    assert len(ds_b) == len(ds)  # same rows -> same split boundaries
    res_b = Experiment(ds_b, fast_cfg(algorithms=("logreg",))).run()

    a, b = res_a["models"]["logreg"], res_b["models"]["logreg"]
    assert a["best_params"] == b["best_params"]
    assert a["confidence_threshold"] == b["confidence_threshold"]
    assert a["grid"] == b["grid"]
    assert a["validation"] == b["validation"]
    assert a["cv"] == b["cv"]
    assert res_a["selection"] == res_b["selection"]
    assert a["test"] != b["test"]  # sanity: the test block itself did change


def test_registry_entries(tmp_path):
    ds = make_dataset(n=3000, phi=0.3, seed=4)
    reg = ModelRegistry(tmp_path)
    res = Experiment(ds, fast_cfg(algorithms=("random_forest",))).run(registry=reg)
    rid = res["models"]["random_forest"]["registry"]["model_id"]
    meta = reg.metadata(rid)
    assert meta["status"] == "candidate"
    assert meta["feature_schema_id"] == ds.schema.id
    assert meta["dataset_fingerprint"] == ds.fingerprint
    assert meta["out_of_sample_test_metrics"]["trading"]["trades"] == res["models"]["random_forest"]["test"]["trading"]["trades"]
    model, _ = reg.load(rid, ds.schema)
    assert model.predict(ds.X.iloc[:5]).shape == (5,)
