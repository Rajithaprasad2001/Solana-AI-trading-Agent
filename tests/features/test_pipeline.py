import numpy as np
import pandas as pd
import pytest

from app.data.validation import DataValidationError
from app.features import (
    FeatureUnavailableError,
    SchemaMismatchError,
    build_feature_frame,
    compute_features,
    inference_row,
    load_default_schema,
    missing_value_stats,
    training_matrix,
    valid_mask,
)
from app.features.legacy import LEGACY_OUTPUT_COLUMNS, legacy_features
from tests.features.helpers import assert_frames_equal_nan, make_candles, make_multi

HOUR = 3_600_000


@pytest.fixture(scope="module")
def schema():
    return load_default_schema()


@pytest.fixture(scope="module")
def candles():
    return make_candles(1500, seed=11)


@pytest.fixture(scope="module")
def base_feats(candles, schema):
    return compute_features(candles, "1h", schema)


# --------------------------------------------------------------- structure

def test_columns_in_schema_order(base_feats, schema):
    assert list(base_feats.columns) == ["timestamp", *schema.base_features]
    assert (base_feats.dtypes.iloc[1:] == "float64").all()


def test_warmup_rows_are_nan_then_all_valid(base_feats, schema):
    for name in schema.base_features:
        w = schema.warmup(name)
        col = base_feats[name]
        assert col.iloc[:w].isna().all(), name
        assert np.isfinite(col.iloc[w:]).all(), name
    assert valid_mask(base_feats.assign(**{}), type("S", (), {"feature_order": schema.base_features})()).sum() \
        == len(base_feats) - max(schema.warmup(n) for n in schema.base_features)


def test_warmup_is_nan_never_zero(base_feats):
    assert not (base_feats.iloc[:10, 1:] == 0).any().any()


def test_scale_invariance(candles, schema, base_feats):
    """Features are scale-free: x1000 prices and x1e6 volume give the same values."""
    scaled = candles.copy()
    scaled[["open", "high", "low", "close"]] *= 1000.0
    scaled["volume"] *= 1e6
    other = compute_features(scaled, "1h", schema)
    assert_frames_equal_nan(base_feats, other, schema.base_features, atol=1e-9)


# ------------------------------------------------------------- data quality

def test_invalid_candles_rejected(candles, schema):
    bad = candles.copy()
    bad.loc[700, "high"] = bad.loc[700, "low"] * 0.5
    with pytest.raises(DataValidationError):
        compute_features(bad, "1h", schema)


def test_unsorted_and_duplicate_input_normalized(candles, schema, base_feats):
    shuffled = pd.concat([candles, candles.iloc[[5, 900]]]).sample(frac=1.0, random_state=1)
    out = compute_features(shuffled, "1h", schema)
    assert_frames_equal_nan(base_feats, out, ["timestamp", *schema.base_features])


def test_gap_restarts_indicators(candles, schema):
    gap_at = 1000
    with_gap = candles.drop(index=range(gap_at, gap_at + 3)).reset_index(drop=True)
    out = compute_features(with_gap, "1h", schema)

    # rows after the gap: warm-up again, no value bridges the hole
    for name in schema.base_features:
        w = schema.warmup(name)
        assert out[name].iloc[gap_at: gap_at + w].isna().all(), name

    # values after the gap equal a computation on the post-gap segment alone
    alone = compute_features(with_gap.iloc[gap_at:], "1h", schema)
    after = out.iloc[gap_at:].reset_index(drop=True)
    assert_frames_equal_nan(after, alone, schema.base_features)

    # rows before the gap are untouched
    before = compute_features(candles.iloc[:gap_at], "1h", schema)
    assert_frames_equal_nan(out.iloc[:gap_at], before, schema.base_features)


def test_empty_input(schema):
    out = compute_features(make_candles(0), "1h", schema)
    assert out.empty and list(out.columns) == ["timestamp", *schema.base_features]


# -------------------------------------------------------------- consumers

@pytest.fixture(scope="module")
def full_frame(schema):
    base, ctx = make_multi(24 * 300, seed=5)
    return build_feature_frame(base, schema, ctx)


def test_full_frame_layout(full_frame, schema):
    assert list(full_frame.columns) == ["timestamp", "datetime", *schema.feature_order]
    assert str(full_frame["datetime"].dt.tz) == "UTC"


def test_training_matrix_has_no_missing_values(full_frame, schema):
    X, ts = training_matrix(full_frame, schema)
    assert list(X.columns) == schema.feature_order
    assert np.isfinite(X.to_numpy()).all()
    assert len(X) == int(valid_mask(full_frame, schema).sum()) > 0
    assert ts.is_monotonic_increasing


def test_inference_row_valid(full_frame, schema):
    X = inference_row(full_frame, schema, expected_timestamp=int(full_frame["timestamp"].iloc[-1]))
    assert X.shape == (1, 47) and np.isfinite(X.to_numpy()).all()


def test_inference_row_rejects_invalid(full_frame, schema):
    broken = full_frame.copy()
    broken.loc[broken.index[-1], "rsi_14"] = np.nan
    with pytest.raises(FeatureUnavailableError, match="rsi_14"):
        inference_row(broken, schema)
    with pytest.raises(FeatureUnavailableError, match="expected"):
        inference_row(full_frame, schema, expected_timestamp=0)


def test_inference_rejects_wrong_schema_columns(full_frame, schema):
    with pytest.raises(SchemaMismatchError):
        inference_row(full_frame.drop(columns=["rsi_14"]), schema)


def test_context_required(schema):
    with pytest.raises(SchemaMismatchError, match="4h"):
        build_feature_frame(make_candles(100), schema, {})


def test_missing_value_stats(full_frame, schema):
    stats = missing_value_stats(full_frame, schema)
    assert list(stats["feature"]) == schema.feature_order
    assert stats.set_index("feature").loc["dist_ema_200", "nan"] == 922


# ------------------------------------------------------------------ legacy

def test_legacy_adapter_reproduces_old_create_features_exactly():
    inp = pd.read_csv("tests/fixtures/legacy_v0_input.csv")
    expected = pd.read_csv("tests/fixtures/legacy_v0_expected.csv")
    inp["Datetime"] = pd.to_datetime(inp["Datetime"], utc=True)

    out = legacy_features(inp).reset_index(drop=True)

    assert list(out.columns) == LEGACY_OUTPUT_COLUMNS == list(expected.columns)
    num = LEGACY_OUTPUT_COLUMNS[1:]
    np.testing.assert_allclose(out[num].to_numpy(), expected[num].to_numpy(), rtol=1e-13, atol=0)
    assert (out["Datetime"].astype(str).to_numpy() == expected["Datetime"].astype(str).to_numpy()).all()


def test_no_indicator_math_outside_app_features():
    """Indicator formulas live only in app/features/indicators.py."""
    import pathlib
    import re

    pattern = re.compile(r"\.ewm\(|\.rolling\(|pct_change\(")
    offenders = []
    for path in pathlib.Path(".").rglob("*.py"):
        parts = path.parts
        if parts[0] in {"legacy", "tests", ".git"} or path.as_posix() == "app/features/indicators.py":
            continue
        if pattern.search(path.read_text()):
            offenders.append(path.as_posix())
    assert offenders == []
