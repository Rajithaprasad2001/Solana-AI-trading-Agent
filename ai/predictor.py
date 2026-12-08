import os
import sys
from datetime import datetime, timezone

import joblib
import pandas as pd
import numpy as np

BASE_DIR = os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))
)

if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from ai.labels import label_to_signal
from features.schema import (
    model_feature_names,
    normalize_columns,
    select_features,
)


# ============================================================
# SOLANA AI TRADING AGENT
# LIVE AI PREDICTOR
# ============================================================

MODEL_FILE = "ai/sol_model.joblib"
DATA_FILE = "data/live_sol_features.csv"

# Candle timeframe of the live feature file (audit fix C5)
TIMEFRAME = pd.Timedelta(hours=1)


# ============================================================
# LOAD MODEL
# ============================================================

def load_model():

    if not os.path.exists(MODEL_FILE):

        raise FileNotFoundError(
            f"Model not found: {MODEL_FILE}"
        )

    print("Loading AI model...")

    model = joblib.load(MODEL_FILE)

    print("AI model loaded successfully.")

    return model


# ============================================================
# LOAD LIVE FEATURE DATA
# ============================================================

def load_data():

    if not os.path.exists(DATA_FILE):

        raise FileNotFoundError(
            f"Live feature dataset not found: {DATA_FILE}"
        )

    print("Loading live feature dataset...")

    df = pd.read_csv(DATA_FILE)

    if df.empty:

        raise ValueError(
            "Live feature dataset is empty."
        )

    return df


# ============================================================
# PREPARE FEATURES
# ============================================================

def prepare_features(df, model):

    # --------------------------------------------------------
    # Normalize column names so training and live agree (C1)
    # e.g. live "Close" == trained "close"
    # --------------------------------------------------------

    df = normalize_columns(df)

    # --------------------------------------------------------
    # Exact features used during training, in training order
    # --------------------------------------------------------

    feature_columns = model_feature_names(model)

    print("\nFeatures used by AI model:")

    print(feature_columns)

    # --------------------------------------------------------
    # Latest market row
    # Missing features raise - never filled with zeros
    # --------------------------------------------------------

    latest = df.iloc[-1:].copy()

    X = select_features(
        latest,
        feature_columns
    )

    # --------------------------------------------------------
    # Convert features to numeric
    # --------------------------------------------------------

    for column in X.columns:

        X[column] = pd.to_numeric(
            X[column],
            errors="coerce"
        )

    # --------------------------------------------------------
    # Reject bad values instead of guessing them
    # --------------------------------------------------------

    X = X.replace(
        [np.inf, -np.inf],
        np.nan
    )

    if X.isnull().values.any():

        bad = X.columns[X.isnull().any()].tolist()

        raise ValueError(
            f"Invalid (NaN/inf) values in model input: {bad}"
        )

    # sklearn checks names against feature_names_in_
    X.columns = list(model.feature_names_in_)

    return X, latest


# ============================================================
# CLOSED-CANDLE GUARD (C5)
# ============================================================

def assert_candle_closed(latest, now=None, timeframe=TIMEFRAME):

    """
    Refuse to predict on a candle that is still forming.

    A candle opened at T closes at T + timeframe.
    """

    if "datetime" not in latest.columns:

        raise ValueError(
            "Live features have no datetime column; "
            "cannot verify the candle is closed."
        )

    opened = pd.to_datetime(
        latest["datetime"].iloc[0],
        utc=True
    )

    if pd.isna(opened):

        raise ValueError(
            "Latest candle has an invalid datetime."
        )

    if now is None:

        now = datetime.now(timezone.utc)

    now = pd.Timestamp(now)

    if now.tzinfo is None:

        now = now.tz_localize("UTC")

    if opened + timeframe > now:

        raise ValueError(
            f"Latest candle ({opened}) is not closed yet; "
            "refusing to predict on incomplete data."
        )


# ============================================================
# GET CURRENT PRICE
# ============================================================

def get_current_price(latest):

    possible_columns = [
        "close"
    ]

    for column in possible_columns:

        if column in latest.columns:

            return float(
                latest[column].iloc[0]
            )

    return None


# ============================================================
# GET TIMESTAMP
# ============================================================

def get_timestamp(latest):

    possible_columns = [
        "datetime",
        "timestamp"
    ]

    for column in possible_columns:

        if column in latest.columns:

            return str(
                latest[column].iloc[0]
            )

    return "Unknown"


# ============================================================
# CONVERT CLASS TO SIGNAL
# ============================================================

def class_to_signal(prediction):

    """1 = BUY, 0 = HOLD, -1 = SELL (see ai/labels.py)."""

    return label_to_signal(prediction)


# ============================================================
# PREDICT
# ============================================================

def predict(now=None):

    print("\n")
    print("=" * 60)
    print("SOLANA AI LIVE PREDICTOR")
    print("=" * 60)

    # --------------------------------------------------------
    # Load model
    # --------------------------------------------------------

    model = load_model()

    # --------------------------------------------------------
    # Load LIVE features
    # --------------------------------------------------------

    df = load_data()

    print(
        f"Live feature rows : {len(df)}"
    )

    # --------------------------------------------------------
    # Prepare latest features
    # --------------------------------------------------------

    X, latest = prepare_features(
        df,
        model
    )

    # --------------------------------------------------------
    # Never predict on an incomplete candle (C5)
    # --------------------------------------------------------

    assert_candle_closed(
        latest,
        now=now
    )

    # --------------------------------------------------------
    # AI prediction
    # --------------------------------------------------------

    prediction = model.predict(X)[0]

    # --------------------------------------------------------
    # Probabilities
    # --------------------------------------------------------

    probabilities = None

    if hasattr(model, "predict_proba"):

        probabilities = model.predict_proba(X)[0]

    # --------------------------------------------------------
    # Convert prediction to signal
    # --------------------------------------------------------

    signal = class_to_signal(
        prediction
    )

    # --------------------------------------------------------
    # Current price
    # --------------------------------------------------------

    current_price = get_current_price(
        latest
    )

    # --------------------------------------------------------
    # Timestamp
    # --------------------------------------------------------

    timestamp = get_timestamp(
        latest
    )

    # ========================================================
    # DISPLAY
    # ========================================================

    print("\n" + "=" * 60)
    print("AI LIVE PREDICTION")
    print("=" * 60)

    print(
        f"\nTime        : {timestamp}"
    )

    if current_price is not None:

        print(
            f"SOL Price   : ${current_price:.4f}"
        )

    print(
        f"Prediction  : {prediction}"
    )

    print(
        f"Signal      : {signal}"
    )

    # --------------------------------------------------------
    # Probability
    # --------------------------------------------------------

    if probabilities is not None:

        print("\nPrediction probabilities:")

        classes = model.classes_

        for cls, probability in zip(
            classes,
            probabilities
        ):

            label = class_to_signal(
                cls
            )

            print(
                f"{label:<10}: "
                f"{probability * 100:.2f}%"
            )

        confidence = float(
            np.max(probabilities)
        )

        print(
            f"\nConfidence  : "
            f"{confidence * 100:.2f}%"
        )

    print("\n" + "=" * 60)

    return {

        "signal": signal,

        "prediction": int(
            prediction
        ),

        "price": current_price,

        "timestamp": timestamp,

        "probabilities": probabilities,

        "confidence": (
            float(np.max(probabilities))
            if probabilities is not None
            else None
        )
    }


# ============================================================
# MAIN
# ============================================================

if __name__ == "__main__":

    try:

        result = predict()

    except Exception as e:

        print("\nERROR:")
        print(str(e))

        raise