"""Look-ahead bias tests: features at time t use only information known at t."""

import numpy as np
import pandas as pd
import pytest

from app.data.timeframes import timeframe_to_ms
from app.features import build_feature_frame, compute_features, load_default_schema
from app.features.multitimeframe import align_context
from tests.features.helpers import T0, assert_frames_equal_nan, known_at, make_candles, make_multi

HOUR = 3_600_000


@pytest.fixture(scope="module")
def schema():
    return load_default_schema()


@pytest.fixture(scope="module")
def candles():
    return make_candles(1600, seed=21)


@pytest.fixture(scope="module")
def full(candles, schema):
    return compute_features(candles, "1h", schema)


# ------------------------------------------------------------------- base

@pytest.mark.parametrize("cut", [1, 25, 300, 923, 924, 1200, 1599])
def test_prefix_invariance(candles, full, schema, cut):
    """Adding later candles never changes earlier feature values (exactly)."""
    prefix = compute_features(candles.iloc[:cut], "1h", schema)
    assert_frames_equal_nan(prefix, full.iloc[:cut], schema.base_features)


def test_future_perturbation_does_not_touch_past(candles, full, schema):
    t = 1100
    rng = np.random.default_rng(0)
    altered = candles.copy()
    shock = 1 + rng.normal(0, 0.05, len(altered) - t)
    for col in ("open", "high", "low", "close"):
        altered.loc[t:, col] *= shock
    altered.loc[t:, "high"] = altered.loc[t:, ["open", "high", "low", "close"]].max(axis=1)
    altered.loc[t:, "low"] = altered.loc[t:, ["open", "high", "low", "close"]].min(axis=1)
    altered.loc[t:, "volume"] *= 3

    out = compute_features(altered, "1h", schema)

    assert_frames_equal_nan(out.iloc[:t], full.iloc[:t], schema.base_features)
    # sanity: the test is sensitive, the future rows did change
    assert not np.allclose(out["ret_1"].iloc[t:], full["ret_1"].iloc[t:])


def test_each_row_depends_only_on_its_past(candles, full, schema):
    """Row i computed from candles[:i+1] alone equals the full computation."""
    for i in (930, 1001, 1350, 1599):
        alone = compute_features(candles.iloc[: i + 1], "1h", schema).iloc[[-1]]
        assert_frames_equal_nan(alone, full.iloc[[i]], schema.base_features)


def test_rolling_windows_exclude_future(schema):
    """A single spike affects only rows at/after it."""
    c = make_candles(1200, seed=4)
    spiked = c.copy()
    spiked.loc[1000, "volume"] *= 50
    spiked.loc[1000, "high"] *= 1.05
    a = compute_features(c, "1h", schema)
    b = compute_features(spiked, "1h", schema)
    assert_frames_equal_nan(a.iloc[:1000], b.iloc[:1000], schema.base_features)
    assert b["volume_z_20"].iloc[1000] > a["volume_z_20"].iloc[1000]


# ---------------------------------------------------------- multi-timeframe

def test_context_candle_visible_exactly_at_its_close():
    ctx = pd.DataFrame({"timestamp": [T0 + 4 * HOUR * k for k in range(4)], "x": [0.0, 1.0, 2.0, 3.0]})
    base_ts = np.array([T0 + HOUR * k for k in range(12)])
    out = align_context(base_ts, "1h", ctx, "4h", include_source=True)
    # base candle k closes at T0+(k+1)h; 4h candle j is known from T0+4(j+1)h
    expected_src = [np.nan] * 3 + [0] * 4 + [1] * 4 + [2]
    got = [(s - T0) / (4 * HOUR) if not pd.isna(s) else np.nan for s in out["_source_open_ms"]]
    np.testing.assert_array_equal(got, expected_src)


def test_alignment_never_uses_unclosed_context():
    base, ctx = make_multi(24 * 30)
    for tf in ("4h", "1d"):
        out = align_context(base["timestamp"], "1h", ctx[tf][["timestamp", "close"]], tf, include_source=True)
        src = out["_source_open_ms"].to_numpy()
        ok = ~np.isnan(src)
        decision = base["timestamp"].to_numpy() + HOUR
        assert (src[ok] + timeframe_to_ms(tf) <= decision[ok]).all()
        # and it is the LATEST such candle
        assert (src[ok] + 2 * timeframe_to_ms(tf) > decision[ok]).all()


def test_missing_context_candle_gives_nan_not_stale_value():
    base, ctx = make_multi(24 * 5)
    four = ctx["4h"][["timestamp", "close"]]
    dropped_open = int(four["timestamp"].iloc[10])
    out = align_context(base["timestamp"], "1h", four[four["timestamp"] != dropped_open], "4h")
    decision = base["timestamp"] + HOUR
    window = (decision >= dropped_open + 4 * HOUR) & (decision < dropped_open + 8 * HOUR)
    assert out.loc[window.to_numpy(), "close"].isna().all()
    assert out.loc[~window.to_numpy()].iloc[30:]["close"].notna().all()


@pytest.fixture(scope="module")
def mtf(schema):
    base, ctx = make_multi(24 * 330, seed=9)
    return base, ctx, build_feature_frame(base, schema, ctx)


def test_full_frame_prefix_invariance_with_future_context_available(mtf, schema):
    """Truncated base + the FULL context history (incl. future HTF candles)
    must equal the full frame: unavailable context is ignored."""
    base, ctx, full = mtf
    for cut in (24 * 260 + 5, 24 * 300 + 17):
        part = build_feature_frame(base.iloc[:cut], schema, ctx)
        assert_frames_equal_nan(part, full.iloc[:cut], schema.feature_order)


def test_full_frame_matches_point_in_time_context(mtf, schema):
    """Same result if context is restricted to what was known at that time."""
    base, ctx, full = mtf
    cut = 24 * 280 + 7
    decision = int(base["timestamp"].iloc[cut - 1]) + HOUR
    known = {tf: known_at(df, tf, decision) for tf, df in ctx.items()}
    part = build_feature_frame(base.iloc[:cut], schema, known)
    assert_frames_equal_nan(part.iloc[[-1]], full.iloc[[cut - 1]], schema.feature_order)


def test_context_perturbation_only_affects_rows_after_its_close(mtf, schema):
    base, ctx, full = mtf
    j = 1500  # a 4h candle
    altered = {k: v.copy() for k, v in ctx.items()}
    altered["4h"].loc[j, ["close", "high"]] *= 1.03
    out = build_feature_frame(base, schema, altered)
    known_from = int(ctx["4h"]["timestamp"].iloc[j]) + 4 * HOUR
    decision = base["timestamp"] + HOUR
    before = (decision < known_from).to_numpy()
    assert_frames_equal_nan(out.loc[before], full.loc[before], schema.feature_order)
    first_after = int(np.argmax(~before))
    assert out["4h__ret_1"].iloc[first_after] != full["4h__ret_1"].iloc[first_after]


# ---------------------------------------------- live window == full history

def test_live_window_matches_full_history(mtf, schema):
    """Recomputing only min_history bars (what live does) reproduces the
    full-history values within the convergence tolerance."""
    base, ctx, full = mtf
    tail_base = base.tail(schema.min_history("1h"))
    tail_ctx = {tf: df.tail(schema.min_history(tf) + 1) for tf, df in ctx.items()}
    live = build_feature_frame(tail_base, schema, tail_ctx).iloc[[-1]]
    ref = full.iloc[[-1]]
    assert np.isfinite(live[schema.feature_order].to_numpy()).all()
    for name in schema.feature_order:
        bounded_0_100 = any(k in name for k in ("rsi", "adx", "di_"))
        tol = 2e-2 if bounded_0_100 else 2e-4
        assert abs(live[name].iloc[0] - ref[name].iloc[0]) <= tol, name


def test_shorter_window_than_min_history_is_rejected(mtf, schema):
    from app.features import FeatureUnavailableError, inference_row

    base, ctx, _ = mtf
    short = build_feature_frame(base.tail(schema.min_history("1h") - 1), schema, ctx)
    with pytest.raises(FeatureUnavailableError, match="dist_ema_200"):
        inference_row(short, schema)
