import numpy as np
import pandas as pd
import pytest

from app.ml.costs import CostModel
from app.ml.labels import BUY, HOLD, SELL, LabelConfig, label_to_signal, make_labels

HOUR = 3_600_000


def candles(opens, closes, start=0):
    n = len(opens)
    return pd.DataFrame({"timestamp": start + HOUR * np.arange(n), "open": opens, "close": closes,
                         "high": np.maximum(opens, closes), "low": np.minimum(opens, closes), "volume": 1.0})


# ------------------------------------------------------------------ costs

def test_long_return_exact():
    c = CostModel(fee_rate=0.001, slippage_rate=0.0005)
    expected = (110 * 0.9995 * 0.999) / (100 * 1.0005 * 1.001) - 1
    assert c.long_return(100.0, 110.0) == pytest.approx(expected, rel=1e-12)


def test_short_return_exact():
    c = CostModel(fee_rate=0.001, slippage_rate=0.0005)
    e, x = 100 * 0.9995, 90 * 1.0005
    assert c.short_return(100.0, 90.0) == pytest.approx((e * 0.999 - x * 1.001) / e, rel=1e-12)


def test_flat_price_loses_costs_both_ways():
    c = CostModel()
    assert c.long_return(100.0, 100.0) < 0 and c.short_return(100.0, 100.0) < 0
    assert c.long_return(100.0, 100.0) == pytest.approx(-c.round_trip_cost, abs=2e-5)


def test_zero_costs_are_symmetric():
    c = CostModel(0.0, 0.0)
    assert c.long_return(100.0, 103.0) == pytest.approx(0.03)
    assert c.short_return(100.0, 103.0) == pytest.approx(-0.03)


def test_invalid_costs_rejected():
    with pytest.raises(ValueError):
        CostModel(fee_rate=-0.001)


# ----------------------------------------------------------------- labels

def test_threshold_boundaries():
    """A move must beat the round-trip cost to be BUY/SELL."""
    cfg = LabelConfig(horizon_bars=1)
    cost = cfg.costs.round_trip_cost
    # decision rows 0..3; each label uses open[t+1] -> close[t+1]
    opens = [100, 100, 100, 100, 100]
    closes = [100, 100 * (1 + cost + 0.001), 100 * (1 + cost - 0.001), 100 * (1 - cost - 0.001), 100]
    lab = make_labels(candles(opens, closes), cfg)["label"].tolist()
    assert lab[:4] == [BUY, HOLD, SELL, HOLD]
    assert np.isnan(lab[4])  # no future candle


def test_min_edge_widens_hold_band():
    opens, closes = [100, 100, 100], [100, 100.6, 100]
    assert make_labels(candles(opens, closes), LabelConfig(horizon_bars=1))["label"].iloc[0] == BUY
    assert make_labels(candles(opens, closes), LabelConfig(horizon_bars=1, min_edge=0.01))["label"].iloc[0] == HOLD


def test_label_uses_next_open_and_horizon_close_only():
    rng = np.random.default_rng(0)
    n, h, t = 30, 6, 10
    o, c = 100 + rng.normal(0, 1, n), 100 + rng.normal(0, 1, n)
    base = make_labels(candles(o, c), LabelConfig(horizon_bars=h)).iloc[t]
    # changing anything except open[t+1] and close[t+h] leaves row t unchanged
    o2, c2 = o.copy(), c.copy()
    for k in range(n):
        if k != t + 1:
            o2[k] *= 1.5
        if k != t + h:
            c2[k] *= 0.5
    again = make_labels(candles(o2, c2), LabelConfig(horizon_bars=h)).iloc[t]
    assert again["long_return"] == base["long_return"] and again["label"] == base["label"]
    assert again["entry_open"] == o[t + 1] and again["exit_close"] == c[t + h]


def test_last_h_rows_undefined():
    lab = make_labels(candles([100.0] * 20, [100.0] * 20), LabelConfig(horizon_bars=6))
    assert lab["label"].iloc[-6:].isna().all() and lab["label"].iloc[:-6].notna().all()


def test_gap_inside_horizon_makes_label_undefined():
    df = candles([100.0] * 20, [101.0] * 20).drop(index=8).reset_index(drop=True)
    lab = make_labels(df, LabelConfig(horizon_bars=6))
    ts = lab["timestamp"].to_numpy()
    for i, t in enumerate(ts):
        crosses = t < 8 * HOUR <= t + 6 * HOUR
        if crosses:
            assert np.isnan(lab["label"].iloc[i]), i
    assert lab["label_end_ms"].iloc[0] == 6 * HOUR


def test_label_ids_change_with_config():
    assert LabelConfig().id != LabelConfig(horizon_bars=12).id
    assert LabelConfig().id != LabelConfig(costs=CostModel(fee_rate=0.00075)).id
    assert LabelConfig().id == LabelConfig().id


def test_signal_mapping_single_source():
    import ai.labels as legacy
    assert legacy.label_to_signal is label_to_signal
    assert [label_to_signal(x) for x in (1, 0, -1, 7)] == ["BUY", "HOLD", "SELL", "HOLD"]
