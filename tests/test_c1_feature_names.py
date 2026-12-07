"""C1: training and live inference use the same (lowercase) feature names."""

import joblib
import numpy as np
import pandas as pd
import pytest
from sklearn.ensemble import RandomForestClassifier

import ai.predictor as predictor
import live_feed
from features.schema import (
    model_feature_names,
    normalize_columns,
    select_features,
)


def test_normalize_columns_lowercases_and_strips():
    df = pd.DataFrame(columns=[" Open", "Close ", "rsi_14"])
    assert list(normalize_columns(df).columns) == ["open", "close", "rsi_14"]


def test_normalize_columns_rejects_collisions():
    df = pd.DataFrame(columns=["Close", "close"])
    with pytest.raises(ValueError, match="collide"):
        normalize_columns(df)


def test_missing_feature_raises_instead_of_zero_fill():
    df = pd.DataFrame({"open": [1.0]})
    with pytest.raises(ValueError, match="Missing features"):
        select_features(df, ["open", "close"])


def test_capitalised_live_columns_match_lowercase_model():
    X_train = pd.DataFrame({"close": [1.0, 2.0, 3.0, 4.0], "volume": [1, 2, 3, 4.0]})
    model = RandomForestClassifier(n_estimators=5, random_state=0)
    model.fit(X_train, [1, 0, -1, 1])

    live = pd.DataFrame(
        {"Datetime": ["2026-01-01 00:00:00+00:00"], "Close": [2.5], "Volume": [3.0]}
    )
    X, latest = predictor.prepare_features(live, model)

    assert list(X.columns) == ["close", "volume"]
    assert model.predict(X).shape == (1,)


def test_real_model_accepts_real_live_feature_file():
    """Regression on the shipped artifacts that crashed main.py step 3."""
    model = joblib.load("ai/sol_model.joblib")
    live = pd.read_csv("data/live_sol_features.csv")

    X, _ = predictor.prepare_features(live, model)

    assert list(X.columns) == model_feature_names(model)
    assert np.isfinite(X.to_numpy(dtype=float)).all()


def test_live_pipeline_end_to_end_offline(synthetic_candles, tmp_path, monkeypatch):
    """live_feed.create_features -> predictor.predict with the real model."""
    feature_file = tmp_path / "live_features.csv"
    monkeypatch.setattr(live_feed, "FEATURE_OUTPUT_FILE", str(feature_file))
    monkeypatch.setattr(predictor, "DATA_FILE", str(feature_file))

    live_feed.create_features(synthetic_candles.copy())

    now = synthetic_candles["Datetime"].iloc[-1] + pd.Timedelta(hours=1)
    result = predictor.predict(now=now)

    assert result["signal"] in {"BUY", "SELL", "HOLD"}
    assert result["prediction"] in {-1, 0, 1}
    assert result["signal"] == predictor.class_to_signal(result["prediction"])
    assert 0.0 <= result["confidence"] <= 1.0
