"""Order blocks exist only at structure breaks; zone, strength, mitigation and invalidation."""

import pytest

from app.smc import SMCConfig
from app.smc.order_blocks import STRENGTH_WEIGHTS
from tests.smc.helpers import (
    BOS_CONTINUATION, BULL_BREAK, EQH_SWEEP, OB_MITIGATION, SMALL, analyze, close_ts, mirror, one, ts,
)


def test_bullish_order_block_from_bos():
    a = analyze(BULL_BREAK)
    ob = one(a.order_blocks, direction="bullish")
    assert ob.detection_ts == ts(5)                    # last bearish candle before the rally
    assert (ob.lower, ob.upper) == (101.2, 102.0)
    assert ob.midpoint == pytest.approx(101.6)
    assert ob.confirmation_ts == close_ts(7)            # known only when the break closes
    assert ob.meta["break_type"] == "BOS"
    assert ob.meta["confirmation_delay_bars"] == 2
    atr = a.bars.atr[a.bars.index_of_close(close_ts(7))]
    assert ob.meta["displacement_atr"] == pytest.approx((104.7 - 102.0) / atr)


def test_strength_score_is_transparent():
    a = analyze(BULL_BREAK)
    ob = one(a.order_blocks, direction="bullish")
    comp = ob.meta["strength_components"]
    assert comp["fvg"] == 1.0                    # bullish FVG [102.0, 102.5] confirmed on the break candle
    assert comp["volume"] == pytest.approx(0.5)  # constant volume -> ratio 1.0
    assert comp["liquidity_sweep"] == 0.0
    expected = 100 * sum(STRENGTH_WEIGHTS[k] * v for k, v in comp.items())
    assert ob.meta["strength"] == pytest.approx(expected)
    assert 0 <= ob.meta["strength"] <= 100


def test_bearish_order_block_mirror():
    ob = one(analyze(mirror(BULL_BREAK)).order_blocks, direction="bearish")
    assert ob.detection_ts == ts(5)
    assert (ob.lower, ob.upper) == (pytest.approx(98.0), pytest.approx(98.8))


def test_second_bos_gets_its_own_order_block():
    a = analyze(BOS_CONTINUATION)
    obs = [o for o in a.order_blocks if o.direction == "bullish"]
    assert [(o.detection_ts, o.lower, o.upper) for o in obs] == [(ts(5), 101.2, 102.0), (ts(12), 104.2, 105.3)]


def test_no_order_block_without_a_structure_break():
    """EQH_SWEEP has several bearish candles but no close beyond a swing: no OB at all."""
    a = analyze(EQH_SWEEP)
    assert a.structure == [] and a.order_blocks == []


def test_only_the_last_opposite_candle_is_used():
    a = analyze(BULL_BREAK)
    assert [o.detection_ts for o in a.order_blocks if o.direction == "bullish"] == [ts(5)]  # rows 3, 4 are not OBs


def test_candle_zone_rule():
    cfg = SMCConfig(swing_left=2, swing_right=2, ob_zone="candle")
    ob = one(analyze(BULL_BREAK, cfg=cfg).order_blocks, direction="bullish")
    assert (ob.lower, ob.upper) == (101.2, 102.0)   # here j == m, so both rules agree
    assert ob.meta["zone_rule"] == "candle"


def test_displacement_filter():
    strict = SMCConfig(swing_left=2, swing_right=2, ob_min_displacement_atr=5.0)
    assert analyze(BULL_BREAK, cfg=strict).order_blocks == []


def test_mitigation_then_invalidation():
    ob = one(analyze(OB_MITIGATION).order_blocks, direction="bullish")
    assert ob.status_at(close_ts(8)) == "active"
    assert ob.status_at(close_ts(9)) == "mitigated"
    assert ob.value_at(close_ts(9)) == pytest.approx(25.0)    # low 101.8 = 25% into [101.2, 102.0]
    assert ob.valid_at(close_ts(9))
    assert ob.status_at(close_ts(10)) == "invalidated"         # close 101.0 below 101.2
    assert not ob.valid_at(close_ts(10))
    assert ob.end_ts_at() == close_ts(10)


def test_require_fvg_option():
    cfg = SMCConfig(swing_left=2, swing_right=2, ob_require_fvg=True)
    assert len([o for o in analyze(BULL_BREAK, cfg=cfg).order_blocks if o.direction == "bullish"]) == 1
    assert SMALL.ob_require_fvg is False
