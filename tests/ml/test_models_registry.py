import json

import numpy as np
import pandas as pd
import pytest

from app.features.schema import FeatureSchema, SchemaMismatchError
from app.ml.labels import CLASSES
from app.ml.models import (
    AlwaysHold,
    LabelEncodedXGB,
    MajorityClass,
    balanced_sample_weight,
    make_model,
    proba_in_class_order,
)
from app.ml.predictor import ModelPredictor
from app.ml.registry import ModelRegistry, RegistryError
from tests.ml.helpers import base_only_schema


@pytest.fixture(scope="module")
def schema():
    return base_only_schema()


@pytest.fixture(scope="module")
def data(schema):
    rng = np.random.default_rng(0)
    X = pd.DataFrame(rng.normal(size=(600, len(schema.feature_order))), columns=schema.feature_order)
    y = np.where(X.iloc[:, 0] > 0.5, 1, np.where(X.iloc[:, 0] < -0.5, -1, 0))
    return X, y


@pytest.mark.parametrize("algo", ["logreg", "random_forest", "xgboost"])
def test_models_expose_class_order_and_learn(algo, data):
    X, y = data
    params = {"n_estimators": 50} if algo != "logreg" else {}
    m = make_model(algo, params).fit(X, y)
    p = proba_in_class_order(m, X)
    assert p.shape == (len(X), 3) and np.allclose(p.sum(axis=1), 1)
    assert list(np.asarray(m.classes_ if algo != "logreg" else m[-1].classes_)) == list(CLASSES)
    assert (np.array(CLASSES)[p.argmax(1)] == y).mean() > 0.8


@pytest.mark.parametrize("algo", ["logreg", "random_forest", "xgboost"])
def test_reproducible_training(algo, data):
    X, y = data
    params = {"n_estimators": 40} if algo != "logreg" else {}
    a = proba_in_class_order(make_model(algo, params).fit(X, y), X)
    b = proba_in_class_order(make_model(algo, params).fit(X, y), X)
    np.testing.assert_array_equal(a, b)


def test_class_weights_from_training_labels_only():
    w = balanced_sample_weight([1, 1, 1, 0, -1, -1])
    assert w[0] == pytest.approx(6 / (3 * 3)) and w[3] == pytest.approx(6 / (3 * 1))


def test_xgb_rejects_missing_class(data):
    X, _ = data
    with pytest.raises(ValueError, match="lack classes"):
        LabelEncodedXGB(n_estimators=5).fit(X, np.ones(len(X), int))


def test_baselines():
    X = np.zeros((4, 2))
    assert (AlwaysHold().fit(X).predict(X) == 0).all()
    assert (AlwaysHold().fit(X).predict_proba(X)[:, 1] == 1).all()
    m = MajorityClass().fit(X, [1, 1, 0, -1])
    assert (m.predict(X) == 1).all() and np.allclose(m.predict_proba(X)[0], [0.25, 0.25, 0.5])


# ------------------------------------------------------------- registry

@pytest.fixture
def registry(tmp_path):
    return ModelRegistry(tmp_path / "reg")


def _meta():
    return {"algorithm": "random_forest", "hyperparameters": {"n_estimators": 20}, "confidence_threshold": 0.5,
            "label_config": {"horizon_bars": 6}, "training_range": {"first": "a", "last": "b"}}


def test_register_and_reload_predicts_identically(registry, schema, data):
    X, y = data
    m = make_model("random_forest", {"n_estimators": 20}).fit(X, y)
    rec = registry.register(m, _meta(), schema)
    assert rec["status"] == "candidate" and rec["model_version"] == 1
    for key in ("model_id", "algorithm", "feature_schema_id", "label_config", "hyperparameters", "registered_at",
                "model_file_sha256", "dependency_versions", "training_range", "code"):
        assert key in rec
    assert rec["dependency_versions"]["scikit-learn"]
    loaded, meta = registry.load(rec["model_id"], schema)
    np.testing.assert_array_equal(loaded.predict_proba(X), m.predict_proba(X))
    assert registry.index()[0]["model_id"] == rec["model_id"]
    assert registry.register(m, _meta(), schema)["model_version"] == 2


def test_tampered_model_rejected(registry, schema, data):
    X, y = data
    rec = registry.register(make_model("random_forest", {"n_estimators": 5}).fit(X, y), _meta(), schema)
    path = registry.root / rec["model_id"] / "model.joblib"
    path.write_bytes(path.read_bytes() + b"x")
    with pytest.raises(RegistryError, match="hash"):
        registry.load(rec["model_id"], schema)


def test_schema_mismatch_rejected(registry, schema, data):
    X, y = data
    rec = registry.register(make_model("random_forest", {"n_estimators": 5}).fit(X, y), _meta(), schema)
    other = FeatureSchema(json.loads(json.dumps(schema.data)))
    other.data["version"] = "9.9.9"
    with pytest.raises(SchemaMismatchError):
        registry.load(rec["model_id"], other)


def test_registry_never_writes_legacy_model(tmp_path, schema, data):
    import hashlib
    legacy = open("ai/sol_model.joblib", "rb").read()
    X, y = data
    ModelRegistry(tmp_path).register(make_model("random_forest", {"n_estimators": 5}).fit(X, y), _meta(), schema)
    assert hashlib.sha256(open("ai/sol_model.joblib", "rb").read()).digest() == hashlib.sha256(legacy).digest()


def test_predictor_validates_schema_and_matches_model(registry, schema, data):
    X, y = data
    m = make_model("xgboost", {"n_estimators": 20}).fit(X, y)
    rec = registry.register(m, {**_meta(), "algorithm": "xgboost"}, schema)
    pred = ModelPredictor(registry, rec["model_id"], schema)
    np.testing.assert_allclose(pred.predict_proba(X), proba_in_class_order(m, X))
    with pytest.raises(SchemaMismatchError):
        pred.predict_proba(X[list(reversed(X.columns))])
    bad = X.iloc[[0]].copy()
    bad.iloc[0, 0] = np.nan
    with pytest.raises(ValueError, match="NaN"):
        pred.predict_proba(bad)
    sig = pred.signal(X.iloc[[0]])
    assert sig["signal"] in {"BUY", "SELL", "HOLD"} and set(sig["probabilities"]) == {"BUY", "HOLD", "SELL"}
