"""Classification metrics for 3-class trading labels."""

from __future__ import annotations

import warnings

import numpy as np
from sklearn.metrics import (
    accuracy_score,
    balanced_accuracy_score,
    confusion_matrix,
    log_loss,
    precision_recall_fscore_support,
    roc_auc_score,
)

from app.ml.labels import CLASSES, SIGNAL_BY_LABEL


def _r(x, nd=4):
    return None if x is None or (isinstance(x, float) and not np.isfinite(x)) else round(float(x), nd)


def classification_metrics(y_true, y_pred, proba=None) -> dict:
    y_true = np.asarray(y_true).astype(int)
    y_pred = np.asarray(y_pred).astype(int)
    labels = list(CLASSES)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        p, r, f, s = precision_recall_fscore_support(y_true, y_pred, labels=labels, zero_division=0)
        out = {
            "rows": int(len(y_true)),
            "accuracy": _r(accuracy_score(y_true, y_pred)),
            "balanced_accuracy": _r(balanced_accuracy_score(y_true, y_pred)),
            "macro_precision": _r(p.mean()),
            "macro_recall": _r(r.mean()),
            "macro_f1": _r(f.mean()),
            "per_class": {
                SIGNAL_BY_LABEL[c]: {"precision": _r(p[i]), "recall": _r(r[i]), "f1": _r(f[i]), "support": int(s[i])}
                for i, c in enumerate(labels)
            },
            "confusion_matrix": {
                "labels": [SIGNAL_BY_LABEL[c] for c in labels],
                "rows_true_cols_pred": confusion_matrix(y_true, y_pred, labels=labels).tolist(),
            },
            "true_distribution": {SIGNAL_BY_LABEL[c]: int((y_true == c).sum()) for c in labels},
            "prediction_distribution": {SIGNAL_BY_LABEL[c]: int((y_pred == c).sum()) for c in labels},
        }
        if proba is not None:
            proba = np.clip(np.asarray(proba, dtype="float64"), 1e-12, 1.0)
            proba = proba / proba.sum(axis=1, keepdims=True)
            out["log_loss"] = _r(log_loss(y_true, proba, labels=labels))
            try:
                out["roc_auc_ovr_macro"] = _r(roc_auc_score(y_true, proba, labels=labels, multi_class="ovr", average="macro"))
            except ValueError:
                out["roc_auc_ovr_macro"] = None  # e.g. a class missing from y_true
            out["mean_probability"] = {SIGNAL_BY_LABEL[c]: _r(proba[:, i].mean()) for i, c in enumerate(labels)}
            mx = proba.max(axis=1)
            out["max_probability_quantiles"] = {q: _r(np.quantile(mx, float(q))) for q in ("0.1", "0.5", "0.9", "0.99")}
    return out
