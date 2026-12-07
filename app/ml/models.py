"""Model factories. Every model exposes predict / predict_proba with
``classes_ == [-1, 0, 1]`` (SELL, HOLD, BUY), so evaluation code is shared.

Class balancing is a hyper-parameter ("class_weight"); weights are always
computed from the labels passed to ``fit`` (i.e. training data only).
"""

from __future__ import annotations

from typing import Any

import numpy as np
from sklearn.base import BaseEstimator, ClassifierMixin
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.utils.class_weight import compute_sample_weight
from xgboost import XGBClassifier

from app.ml.labels import CLASSES, HOLD

RANDOM_STATE = 42
N_JOBS = -1


def balanced_sample_weight(y) -> np.ndarray:
    """Inverse-frequency weights from the given (training) labels."""
    return compute_sample_weight("balanced", np.asarray(y))


class AlwaysHold(BaseEstimator, ClassifierMixin):
    """Baseline: never trades."""

    def fit(self, X, y=None):
        self.classes_ = np.array(CLASSES)
        return self

    def predict(self, X):
        return np.full(len(X), HOLD)

    def predict_proba(self, X):
        p = np.zeros((len(X), 3))
        p[:, CLASSES.index(HOLD)] = 1.0
        return p


class MajorityClass(BaseEstimator, ClassifierMixin):
    """Baseline: always predicts the most frequent TRAINING class, with training priors."""

    def fit(self, X, y):
        y = np.asarray(y)
        self.classes_ = np.array(CLASSES)
        counts = np.array([(y == c).sum() for c in CLASSES], dtype="float64")
        self.prior_ = counts / counts.sum()
        self.majority_ = CLASSES[int(np.argmax(counts))]
        return self

    def predict(self, X):
        return np.full(len(X), self.majority_)

    def predict_proba(self, X):
        return np.tile(self.prior_, (len(X), 1))


class LabelEncodedXGB(BaseEstimator, ClassifierMixin):
    """XGBoost with labels -1/0/1 (XGBoost needs 0..K-1) and optional balancing."""

    def __init__(self, class_weight: str | None = None, n_estimators: int = 300, max_depth: int = 3,
                 learning_rate: float = 0.05, subsample: float = 0.8, colsample_bytree: float = 0.8,
                 min_child_weight: float = 5.0, reg_lambda: float = 1.0,
                 random_state: int = RANDOM_STATE, n_jobs: int = N_JOBS):
        self.class_weight = class_weight
        self.n_estimators = n_estimators
        self.max_depth = max_depth
        self.learning_rate = learning_rate
        self.subsample = subsample
        self.colsample_bytree = colsample_bytree
        self.min_child_weight = min_child_weight
        self.reg_lambda = reg_lambda
        self.random_state = random_state
        self.n_jobs = n_jobs

    def fit(self, X, y):
        y = np.asarray(y).astype(int)
        missing = set(CLASSES) - set(np.unique(y))
        if missing:
            raise ValueError(f"Training labels lack classes {sorted(missing)}")
        encoded = np.searchsorted(CLASSES, y)  # -1,0,1 -> 0,1,2
        weights = balanced_sample_weight(y) if self.class_weight == "balanced" else None
        self.model_ = XGBClassifier(
            objective="multi:softprob", num_class=3, tree_method="hist",
            n_estimators=self.n_estimators, max_depth=self.max_depth,
            learning_rate=self.learning_rate, subsample=self.subsample,
            colsample_bytree=self.colsample_bytree, min_child_weight=self.min_child_weight,
            reg_lambda=self.reg_lambda, random_state=self.random_state, n_jobs=self.n_jobs,
            eval_metric="mlogloss",
        )
        self.model_.fit(np.asarray(X, dtype="float32"), encoded, sample_weight=weights)
        self.classes_ = np.array(CLASSES)
        self.n_features_in_ = np.asarray(X).shape[1]
        if hasattr(X, "columns"):
            self.feature_names_in_ = np.asarray(X.columns, dtype=object)
        return self

    def predict_proba(self, X):
        return self.model_.predict_proba(np.asarray(X, dtype="float32"))

    def predict(self, X):
        return self.classes_[np.argmax(self.predict_proba(X), axis=1)]

    @property
    def feature_importances_(self):
        return self.model_.feature_importances_


def make_model(algorithm: str, params: dict[str, Any] | None = None):
    params = dict(params or {})
    if algorithm == "always_hold":
        return AlwaysHold()
    if algorithm == "majority":
        return MajorityClass()
    if algorithm == "logreg":
        return Pipeline([
            ("scale", StandardScaler()),   # fitted on training rows only (inside fit)
            ("clf", LogisticRegression(max_iter=2000, random_state=RANDOM_STATE, **params)),
        ])
    if algorithm == "random_forest":
        defaults = dict(n_estimators=300, max_features="sqrt", random_state=RANDOM_STATE, n_jobs=N_JOBS)
        return RandomForestClassifier(**{**defaults, **params})
    if algorithm == "xgboost":
        return LabelEncodedXGB(**params)
    raise ValueError(f"Unknown algorithm {algorithm!r}")


# Small, deliberate grids (compute-efficient; evaluated on VALIDATION only).
PARAM_GRIDS: dict[str, list[dict]] = {
    "logreg": [
        {"C": c, "class_weight": w} for c in (0.01, 0.1, 1.0) for w in (None, "balanced")
    ],
    "random_forest": [
        {"max_depth": d, "min_samples_leaf": leaf, "class_weight": w}
        for d in (6, 12) for leaf in (50, 200) for w in (None, "balanced_subsample")
    ],
    "xgboost": [
        {"max_depth": d, "learning_rate": lr, "class_weight": w}
        for d in (3, 5) for lr in (0.03, 0.1) for w in (None, "balanced")
    ],
}

TRAINED_ALGORITHMS = ("logreg", "random_forest", "xgboost")


def model_classes(model) -> np.ndarray:
    classes = getattr(model, "classes_", None)
    if classes is None and isinstance(model, Pipeline):
        classes = model[-1].classes_
    return np.asarray(classes)


def proba_in_class_order(model, X) -> np.ndarray:
    """predict_proba with columns ordered as CLASSES (-1, 0, 1)."""
    proba = np.asarray(model.predict_proba(X))
    classes = list(model_classes(model))
    if classes == list(CLASSES):
        return proba
    out = np.zeros((proba.shape[0], 3))
    for j, c in enumerate(classes):
        out[:, CLASSES.index(int(c))] = proba[:, j]
    return out
