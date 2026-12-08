"""ML input: registry loading, default-candidate rule, training-period guard, batch-independent probabilities."""

import numpy as np
import pandas as pd
import pytest
from sklearn.linear_model import LogisticRegression

from app.features.pipeline import build_feature_frame
from app.ml.registry import ModelRegistry
from app.signals.ml_source import PROB_COLUMNS, RegistryMLSource, make_prediction, model_card, select_default_candidate
from tests.ml.helpers import ar_candles, base_only_schema

HOUR = 3_600_000


def _register(reg, schema, algorithm, bal_acc, log_loss, X=None, y=None, status_schema=None):
    model = LogisticRegression(max_iter=5000).fit(X, y) if X is not None else LogisticRegression()
    meta = {"algorithm": algorithm, "confidence_threshold": 0.45,
            "label_config": {"horizon_bars": 6, "timeframe": "1h"},
            "training_range": {"first": "2025-01-01 00:00:00+00:00", "last": "2025-03-01 10:00:00+00:00"},
            "validation_metrics": {"classification": {"balanced_accuracy": bal_acc, "log_loss": log_loss}},
            "selection": {"eligible": False}, "dataset_fingerprint": "fp"}
    return reg.register(model, meta, schema)["model_id"]


@pytest.fixture(scope="module")
def trained(tmp_path_factory):
    schema = base_only_schema()
    candles = ar_candles(1500, phi=0.1, seed=4)
    frame = build_feature_frame(candles, schema, {})
    ok = np.isfinite(frame[schema.feature_order].to_numpy()).all(axis=1)
    X = frame.loc[ok, schema.feature_order]
    y = np.sign(np.r_[np.diff(candles["close"].to_numpy()), 0])[ok].astype(int)
    reg = ModelRegistry(tmp_path_factory.mktemp("reg"))
    mid = _register(reg, schema, "logreg", 0.40, 1.09, X, y)
    return reg, mid, schema, frame


def test_predictions_are_schema_checked_distributions(trained):
    reg, mid, schema, frame = trained
    src = RegistryMLSource(reg, mid, schema)
    p = src.predict_frame(frame)
    assert list(p.columns) == ["timestamp", *PROB_COLUMNS]
    valid = np.isfinite(frame[schema.feature_order].to_numpy()).all(axis=1)
    assert len(p) == valid.sum()
    np.testing.assert_allclose(p[list(PROB_COLUMNS)].sum(axis=1), 1.0, atol=1e-9)
    assert src.info["research_only"] and src.info["status"] == "candidate"
    assert src.info["feature_schema_id"] == schema.id


def test_probabilities_do_not_depend_on_batch_size(trained):
    reg, mid, schema, frame = trained
    src = RegistryMLSource(reg, mid, schema)
    full = src.predict_frame(frame).set_index("timestamp")
    for cut in (400, 777, len(frame)):
        part = src.predict_frame(frame.iloc[:cut]).set_index("timestamp")
        pd.testing.assert_frame_equal(part, full.loc[part.index])
    one = src.predict_frame(frame.iloc[[900]]).set_index("timestamp")
    pd.testing.assert_frame_equal(one, full.loc[one.index])


def test_default_candidate_rule_uses_validation_only(tmp_path):
    schema = base_only_schema()
    reg = ModelRegistry(tmp_path)
    X, y = np.random.default_rng(0).normal(size=(60, len(schema.feature_order))), np.tile([-1, 0, 1], 20)
    X = pd.DataFrame(X, columns=schema.feature_order)
    _register(reg, schema, "logreg", 0.36, 1.10, X, y)
    best = _register(reg, schema, "random_forest", 0.39, 1.12, X, y)
    _register(reg, schema, "xgboost", 0.39, 1.15, X, y)          # tie on balanced accuracy, worse log loss
    assert select_default_candidate(reg, schema) == best
    with pytest.raises(LookupError):
        select_default_candidate(ModelRegistry(tmp_path / "empty"), schema)


def test_training_period_guard():
    card = model_card({"model_id": "m", "label_config": {"horizon_bars": 6, "timeframe": "1h"},
                       "training_range": {"last": "2026-03-06 09:00:00+00:00"}})
    seen = card["training_seen_until_ts"]
    assert seen == int(pd.Timestamp("2026-03-06 16:00:00+00:00").value // 1_000_000)   # = Phase 5 test start
    probs = {"p_sell": 0.3, "p_hold": 0.4, "p_buy": 0.3}
    assert make_prediction(probs, card, seen - HOUR).out_of_sample is False
    assert make_prediction(probs, card, seen).out_of_sample is True
