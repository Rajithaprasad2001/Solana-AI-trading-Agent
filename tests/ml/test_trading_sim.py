import numpy as np
import pandas as pd
import pytest

from app.ml.costs import CostModel
from app.ml.trading import TradingConfig, buy_and_hold, period_returns, simulate_trades

HOUR = 3_600_000


def candles(closes):
    closes = np.asarray(closes, float)
    opens = np.r_[closes[0], closes[:-1]]
    return pd.DataFrame({"timestamp": HOUR * np.arange(len(closes)), "open": opens, "close": closes,
                         "high": np.maximum(opens, closes), "low": np.minimum(opens, closes), "volume": 1.0})


def proba_rows(classes, conf=0.9):
    out = []
    for c in classes:
        p = np.full(3, (1 - conf) / 2)
        p[{-1: 0, 0: 1, 1: 2}[c]] = conf
        out.append(p)
    return np.array(out)


def test_single_long_trade_exact():
    closes = [100, 100, 102, 104, 106, 108, 110, 112, 112, 112]
    c = candles(closes)
    cfg = TradingConfig(horizon_bars=6, costs=CostModel(0.001, 0.0005))
    res = simulate_trades(c["timestamp"].to_numpy()[:3], proba_rows([1, 0, 0]), c, cfg)
    tr = res["trades"].iloc[0]
    assert tr["side"] == "LONG" and tr["entry_ts"] == HOUR and tr["exit_ts"] == 6 * HOUR
    assert tr["entry_open"] == 100 and tr["exit_close"] == 110
    expected = cfg.costs.long_return(100.0, 110.0)
    assert tr["net_return"] == pytest.approx(expected)
    assert res["metrics"]["total_return"] == pytest.approx(expected, abs=1e-6)
    assert res["metrics"]["trades"] == 1 and res["metrics"]["long"]["trades"] == 1


def test_short_trade_profits_when_price_falls():
    c = candles([100, 100, 98, 96, 94, 92, 90, 90])
    res = simulate_trades(c["timestamp"].to_numpy()[:1], proba_rows([-1]), c, TradingConfig(horizon_bars=6))
    assert res["trades"]["side"].iloc[0] == "SHORT" and res["trades"]["net_return"].iloc[0] > 0


def test_no_overlapping_positions():
    c = candles(np.linspace(100, 130, 40))
    ts = c["timestamp"].to_numpy()[:30]
    res = simulate_trades(ts, proba_rows([1] * 30), c, TradingConfig(horizon_bars=6))
    tr = res["trades"]
    assert (tr["entry_ts"].to_numpy()[1:] > tr["exit_ts"].to_numpy()[:-1]).all()
    assert list(tr["decision_ts"] // HOUR) == [0, 6, 12, 18, 24]


def test_confidence_threshold_filters_trades():
    c = candles(np.linspace(100, 110, 30))
    ts = c["timestamp"].to_numpy()[:10]
    p = proba_rows([1] * 10, conf=0.55)
    assert simulate_trades(ts, p, c, TradingConfig(confidence_threshold=0.6))["metrics"]["trades"] == 0
    assert simulate_trades(ts, p, c, TradingConfig(confidence_threshold=0.5))["metrics"]["trades"] > 0


def test_hold_predictions_never_trade():
    c = candles(np.linspace(100, 110, 30))
    res = simulate_trades(c["timestamp"].to_numpy()[:20], proba_rows([0] * 20), c, TradingConfig(confidence_threshold=0.0))
    m = res["metrics"]
    assert m["trades"] == 0 and m["total_return"] == 0.0 and m["max_drawdown"] == 0.0
    assert m["expectancy"] is None and m["profit_factor"] is None


def test_short_disabled():
    c = candles([100, 100, 98, 96, 94, 92, 90, 90])
    res = simulate_trades(c["timestamp"].to_numpy()[:1], proba_rows([-1]), c, TradingConfig(allow_short=False))
    assert res["metrics"]["trades"] == 0


def test_incomplete_horizon_skipped():
    c = candles([100, 101, 102, 103])
    res = simulate_trades(c["timestamp"].to_numpy()[:1], proba_rows([1]), c, TradingConfig(horizon_bars=6))
    assert res["metrics"]["trades"] == 0 and res["metrics"]["skipped_incomplete_horizon"] == 1


def test_drawdown_includes_open_trade_losses():
    closes = [100, 100, 80, 70, 90, 100, 101, 101]
    c = candles(closes)
    res = simulate_trades(c["timestamp"].to_numpy()[:1], proba_rows([1]), c, TradingConfig(horizon_bars=6))
    assert res["metrics"]["max_drawdown"] < -0.25  # intratrade dip to 70 is visible
    assert res["trades"]["net_return"].iloc[0] > 0


def test_position_fraction_scales_returns():
    c = candles([100, 100, 102, 104, 106, 108, 110, 110])
    ts = c["timestamp"].to_numpy()[:1]
    full = simulate_trades(ts, proba_rows([1]), c, TradingConfig(position_fraction=1.0))["metrics"]["total_return"]
    half = simulate_trades(ts, proba_rows([1]), c, TradingConfig(position_fraction=0.5))["metrics"]["total_return"]
    assert half == pytest.approx(full / 2, abs=2e-6)  # metrics are rounded to 6 dp


def test_trade_statistics():
    from app.ml.trading import _trade_stats
    s = _trade_stats(np.array([0.02, -0.01, 0.03, -0.01] * 5))
    assert s["win_rate"] == 0.5 and s["expectancy"] == pytest.approx(0.0075)
    assert s["profit_factor"] == pytest.approx(0.05 / 0.02, rel=1e-6)
    lo, hi = s["expectancy_ci95"]
    assert lo < 0.0075 < hi


def test_buy_and_hold_benchmark():
    c = candles([100, 100, 110, 121])
    out = buy_and_hold(c, 0, 3 * HOUR, CostModel(0.0, 0.0))
    assert out["total_return"] == pytest.approx(0.21)


def test_period_returns_asof_boundaries_and_empty_periods():
    idx = pd.to_datetime([0, HOUR, 2 * HOUR, 3 * HOUR], unit="ms", utc=True)
    curve = pd.Series([100.0, 110.0, 99.0, 108.9], index=idx)
    t = lambda h: pd.Timestamp(int(h * HOUR), unit="ms", tz="UTC")  # noqa: E731
    # boundary between samples uses the last value at or before it (as-of)
    assert period_returns(curve, [t(0), t(1.5), t(3)]) == [pytest.approx(0.10), pytest.approx(-0.01)]
    # growths chain to the total
    r = period_returns(curve, [t(0), t(1), t(2), t(3)])
    assert np.prod([1 + x for x in r]) - 1 == pytest.approx(108.9 / 100 - 1)
    # empty period (start >= end) and a boundary before the curve starts are undefined
    assert period_returns(curve, [t(2), t(2), t(3)]) == [None, pytest.approx(0.10)]
    assert period_returns(curve, [t(-5), t(1)]) == [None]


def test_period_returns_split_open_trade_at_mark_to_market():
    """A trade open across a boundary contributes its mark-to-market P&L to each side."""
    closes = [100, 100, 104, 108, 112, 116, 120, 120, 120, 120]
    c = candles(closes)
    cfg = TradingConfig(horizon_bars=6, costs=CostModel(0.0, 0.0))
    ts = c["timestamp"].to_numpy()[:1]
    eq = simulate_trades(ts, proba_rows([1]), c, cfg)["equity"]
    mid = pd.Timestamp(int(3 * HOUR), unit="ms", tz="UTC")
    first, second = period_returns(eq, [eq.index[0], mid, eq.index[-1]])
    # values are rounded to 6 dp like all reported metrics
    assert first == pytest.approx(108 / 100 - 1, abs=1e-6)   # entry at open[1] = 100, marked at close[3] = 108
    assert second == pytest.approx(120 / 108 - 1, abs=1e-6)
