"""Indicator correctness against independent, loop-based reference implementations."""

import numpy as np
import pandas as pd
import pytest

from app.features import indicators as ind
from tests.features.helpers import make_candles


@pytest.fixture
def c():
    return make_candles(300, seed=3)


def ref_ewm(x, alpha):
    out = np.empty(len(x))
    out[0] = x[0]
    for i in range(1, len(x)):
        out[i] = alpha * x[i] + (1 - alpha) * out[i - 1]
    return out


def test_ema_matches_recursion(c):
    np.testing.assert_allclose(ind.ema(c.close, 20), ref_ewm(c.close.to_numpy(), 2 / 21), rtol=1e-12)


def test_wilder_matches_recursion(c):
    np.testing.assert_allclose(ind.wilder(c.close, 14), ref_ewm(c.close.to_numpy(), 1 / 14), rtol=1e-12)


def test_rsi_reference(c):
    close = c.close.to_numpy()
    d = np.diff(close)
    g, l = ref_ewm(np.clip(d, 0, None), 1 / 14), ref_ewm(np.clip(-d, 0, None), 1 / 14)
    expected = 100 - 100 / (1 + g / l)
    np.testing.assert_allclose(ind.rsi(c.close, 14).to_numpy()[1:], expected, rtol=1e-10)


def test_rsi_edge_cases():
    up = pd.Series(np.arange(1.0, 50.0))
    assert ind.rsi(up, 14).iloc[-1] == 100.0
    down = pd.Series(np.arange(50.0, 1.0, -1))
    assert ind.rsi(down, 14).iloc[-1] == 0.0
    flat = pd.Series(np.full(40, 5.0))
    assert np.isnan(ind.rsi(flat, 14).iloc[-1])  # undefined, not 0 or 50
    assert np.isnan(ind.rsi(up, 14, zero_loss_value=None).iloc[-1])  # legacy behaviour


def test_bollinger_reference(c):
    bb = ind.bollinger(c.close, 20, 2.0)
    w = c.close.to_numpy()[-20:]
    assert bb["middle"].iloc[-1] == pytest.approx(w.mean())
    assert bb["upper"].iloc[-1] == pytest.approx(w.mean() + 2 * w.std(ddof=1))
    assert bb["middle"].iloc[:19].isna().all()


def test_true_range_and_atr(c):
    h, l, cl = c.high.to_numpy(), c.low.to_numpy(), c.close.to_numpy()
    tr = np.r_[h[0] - l[0], np.maximum.reduce([h[1:] - l[1:], abs(h[1:] - cl[:-1]), abs(l[1:] - cl[:-1])])]
    np.testing.assert_allclose(ind.true_range(c.high, c.low, c.close), tr, rtol=1e-12)
    np.testing.assert_allclose(ind.atr(c.high, c.low, c.close, 14, "wilder"), ref_ewm(tr, 1 / 14), rtol=1e-12)
    assert ind.atr(c.high, c.low, c.close, 14, "sma").iloc[-1] == pytest.approx(tr[-14:].mean())
    with pytest.raises(ValueError):
        ind.atr(c.high, c.low, c.close, 14, "nope")


def ref_adx(h, l, cl, n=14):
    """Textbook ADX with a Python loop (Wilder smoothing seeded like ewm adjust=False)."""
    m = len(h)
    pdm, mdm, tr = np.zeros(m), np.zeros(m), np.zeros(m)
    for i in range(1, m):
        up, dn = h[i] - h[i - 1], l[i - 1] - l[i]
        pdm[i] = up if (up > dn and up > 0) else 0.0
        mdm[i] = dn if (dn > up and dn > 0) else 0.0
    tr[0] = h[0] - l[0]
    for i in range(1, m):
        tr[i] = max(h[i] - l[i], abs(h[i] - cl[i - 1]), abs(l[i] - cl[i - 1]))
    a = 1 / n
    atr_ = ref_ewm(tr, a)
    spdm, smdm = ref_ewm(pdm[1:], a), ref_ewm(mdm[1:], a)  # DM starts at bar 1
    pdi = 100 * spdm / atr_[1:]
    mdi = 100 * smdm / atr_[1:]
    dx = 100 * abs(pdi - mdi) / (pdi + mdi)
    return ref_ewm(dx, a), pdi, mdi


def test_adx_reference(c):
    out = ind.adx(c.high, c.low, c.close, 14)
    adx_ref, pdi, mdi = ref_adx(c.high.to_numpy(), c.low.to_numpy(), c.close.to_numpy())
    np.testing.assert_allclose(out["plus_di"].to_numpy()[1:], pdi, rtol=1e-9)
    np.testing.assert_allclose(out["minus_di"].to_numpy()[1:], mdi, rtol=1e-9)
    np.testing.assert_allclose(out["adx"].to_numpy()[1:], adx_ref, rtol=1e-9)
    assert out.iloc[0].isna().all()
    assert ((out.dropna() >= 0) & (out.dropna() <= 100)).all().all()


def test_adx_trend_direction():
    n = 200
    close = pd.Series(np.linspace(100, 200, n))
    out = ind.adx(close * 1.001, close * 0.999, close, 14)
    assert out["plus_di"].iloc[-1] > out["minus_di"].iloc[-1]
    assert out["adx"].iloc[-1] > 50


def test_macd_definition(c):
    m = ind.macd(c.close, 12, 26, 9)
    np.testing.assert_allclose(m["macd"], ind.ema(c.close, 12) - ind.ema(c.close, 26))
    np.testing.assert_allclose(m["hist"], m["macd"] - m["signal"])


def test_range_position_bounds_and_zero_range(c):
    rp = ind.range_position(c.high, c.low, c.close, 24).dropna()
    assert ((rp >= 0) & (rp <= 1)).all()
    flat = pd.Series(np.full(30, 1.0))
    assert ind.range_position(flat, flat, flat, 24).dropna().empty  # 0/0 -> NaN


def test_volume_features():
    const = pd.Series(np.full(40, 7.0))
    assert ind.volume_ratio(const, 20).iloc[-1] == 1.0
    assert np.isnan(ind.zscore(const, 20).iloc[-1])  # std 0 -> NaN, never 0 or inf
    v = pd.Series(np.r_[np.full(19, 10.0), 30.0])
    assert ind.volume_ratio(v, 20).iloc[-1] == pytest.approx(30 / 11)


def test_division_by_zero_gives_nan_not_inf():
    out = ind._safe_div(pd.Series([1.0, 0.0, -1.0]), pd.Series([0.0, 0.0, 2.0]))
    assert np.isnan(out.iloc[0]) and np.isnan(out.iloc[1]) and out.iloc[2] == -0.5


def test_inputs_not_mutated(c):
    before = c.copy()
    ind.adx(c.high, c.low, c.close)
    ind.rsi(c.close)
    pd.testing.assert_frame_equal(c, before)
