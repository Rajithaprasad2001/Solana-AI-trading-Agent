"""Liquidity levels, equal highs/lows pools, sweeps vs breakouts."""

import pytest

from app.smc import SMCConfig
from tests.smc.helpers import EQH_BREAKOUT, EQH_SWEEP, SMALL, analyze, close_ts, mirror, one, ts


def test_buy_and_sell_side_levels_from_swings():
    a = analyze(EQH_SWEEP)
    bsl = sorted(o.upper for o in a.liquidity_levels if o.label == "BSL")
    ssl = sorted(o.upper for o in a.liquidity_levels if o.label == "SSL")
    assert bsl == [103.0, 103.05] and ssl == [101.0, 101.3]
    level = one(a.liquidity_levels, label="BSL", detection_ts=ts(2))
    assert level.confirmation_ts == close_ts(4)       # created with its swing


def test_equal_highs_pool():
    a = analyze(EQH_SWEEP)
    pool = one(a.liquidity_pools, label="EQH")
    assert pool.upper == 103.05 and pool.meta["touches"] == 2
    assert [m["ts"] for m in pool.meta["members"]] == [ts(2), ts(6)]
    assert pool.confirmation_ts == close_ts(8)
    assert abs(103.05 - 103.0) <= pool.meta["tolerance"]


def test_second_equal_high_does_not_sweep_the_first():
    """103.05 exceeds 103.0 by less than the sweep excursion (0.1 ATR): no sweep at row 6."""
    a = analyze(EQH_SWEEP)
    assert one(a.liquidity_levels, label="BSL", detection_ts=ts(2)).status_at(close_ts(9)) == "active"
    assert all(s.detection_ts != ts(6) for s in a.sweeps)


def test_bearish_sweep_of_equal_highs():
    a = analyze(EQH_SWEEP)
    sweep = one(a.sweeps, direction="bearish")
    assert sweep.detection_ts == ts(10) and sweep.confirmation_ts == close_ts(10)
    assert sweep.upper == 103.05 and sweep.meta["pool_swept"] is True and sweep.meta["max_touches"] == 2
    assert sweep.meta["extreme"] == 103.3 and sweep.meta["close"] == 102.8
    pool = one(a.liquidity_pools, label="EQH")
    assert pool.id in sweep.meta["swept_ids"]
    assert pool.status_at(close_ts(10)) == "swept" and not pool.valid_at(close_ts(10))


def test_bullish_sweep_of_equal_lows():
    a = analyze(mirror(EQH_SWEEP))
    pool = one(a.liquidity_pools, label="EQL")
    assert pool.upper == pytest.approx(96.95)
    sweep = one(a.sweeps, direction="bullish")
    assert sweep.detection_ts == ts(10) and sweep.meta["pool_swept"] is True
    assert pool.status_at() == "swept"


def test_breakout_is_not_a_sweep():
    a = analyze(EQH_BREAKOUT)
    pool = one(a.liquidity_pools, label="EQH")
    assert pool.status_at() == "broken"
    assert a.sweeps == []
    assert [(o.type, o.direction, o.detection_ts) for o in a.structure] == [("bos", "bullish", ts(10))]


def test_tolerance_controls_equal_highs():
    tight = SMCConfig(swing_left=2, swing_right=2, eq_tolerance_atr=0.01)  # 0.05 apart > 0.01 ATR
    assert analyze(EQH_SWEEP, cfg=tight).liquidity_pools == []


def test_third_equal_high_extends_and_supersedes_the_pool():
    rows = EQH_SWEEP[:10] + [
        (102.4, 103.02, 102.3, 102.6),   # row 10: third high, within tolerance, no sweep
        (102.6, 102.7, 101.8, 102.0),
        (102.0, 102.1, 101.6, 101.7),    # row 12 confirms it
    ]
    a = analyze(rows)
    old = one(a.liquidity_pools, label="EQH", detection_ts=ts(2), confirmation_ts=close_ts(8))
    new = one(a.liquidity_pools, label="EQH", confirmation_ts=close_ts(12))
    assert new.meta["touches"] == 3 and new.upper == 103.05
    assert old.status_at(close_ts(11)) == "active"
    assert old.status_at(close_ts(12)) == "superseded"
    assert new.detection_ts == ts(2)                    # line starts at the first member


def test_levels_expire():
    cfg = SMCConfig(swing_left=2, swing_right=2, liquidity_max_age_bars=2)
    a = analyze(EQH_SWEEP, cfg=cfg)
    level = one(a.liquidity_levels, label="BSL", detection_ts=ts(2))
    assert level.status_at(close_ts(6)) == "expired"
    assert SMALL.liquidity_max_age_bars == 1000
