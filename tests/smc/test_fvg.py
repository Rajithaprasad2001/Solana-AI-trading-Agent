"""Fair value gaps: boundaries, midpoint, size, timestamps, partial vs full mitigation."""

import pytest

from app.smc import SMCConfig
from tests.smc.helpers import FVG_BULL, analyze, candles, close_ts, mirror, one, ts
from app.smc import SMCEngine


def test_bullish_fvg_fields():
    a = analyze(FVG_BULL)
    f = one(a.fvgs, direction="bullish", detection_ts=ts(1))
    assert (f.lower, f.upper) == (100.4, 101.0)
    assert f.midpoint == pytest.approx(100.7)
    assert f.meta["size_pct"] == pytest.approx(0.6 / 100.7 * 100)
    assert f.confirmation_ts == close_ts(2)          # all three candles closed
    assert f.meta["candle_ts"] == [ts(0), ts(1), ts(2)]
    assert f.meta["confirmation_delay_bars"] == 1


def test_bullish_fvg_partial_then_full_mitigation():
    f = one(analyze(FVG_BULL).fvgs, direction="bullish", detection_ts=ts(1))
    assert f.status_at(close_ts(2)) == "active" and f.value_at(close_ts(2)) == 0.0
    assert f.status_at(close_ts(3)) == "active"                       # row 3 low 102.0 stays above
    assert f.status_at(close_ts(4)) == "partially_mitigated"
    assert f.value_at(close_ts(4)) == pytest.approx(50.0)             # low 100.7 = halfway
    assert f.valid_at(close_ts(4))
    assert f.status_at(close_ts(5)) == "fully_mitigated"
    assert f.value_at(close_ts(5)) == 100.0 and not f.valid_at(close_ts(5))
    assert f.end_ts_at() == close_ts(5)


def test_bearish_fvg_mirror():
    f = one(analyze(mirror(FVG_BULL)).fvgs, direction="bearish", detection_ts=ts(1))
    assert (f.lower, f.upper) == (pytest.approx(99.0), pytest.approx(99.6))
    assert f.status_at(close_ts(4)) == "partially_mitigated"
    assert f.value_at(close_ts(4)) == pytest.approx(50.0)
    assert f.status_at(close_ts(5)) == "fully_mitigated"


def test_fvg_not_visible_before_confirmation():
    a = analyze(FVG_BULL)
    assert all(o.detection_ts != ts(1) for o in a.as_of(close_ts(2) - 1).objects["fvgs"])
    assert any(o.detection_ts == ts(1) for o in a.as_of(close_ts(2)).objects["fvgs"])


def test_min_size_filter():
    big = SMCConfig(swing_left=2, swing_right=2, fvg_min_size_atr=1.0)   # 0.6 gap < 1 ATR
    assert not [f for f in analyze(FVG_BULL, cfg=big).fvgs if f.detection_ts == ts(1)]


def test_fvg_across_a_missing_candle_is_rejected():
    df = candles(FVG_BULL)
    gapped = df.drop(index=50 + 1).reset_index(drop=True)   # remove the middle candle b
    a = SMCEngine(SMCConfig(swing_left=2, swing_right=2)).analyze(gapped, symbol="SOL/USDT", timeframe="1h")
    assert a.bars.seg.max() == 1
    assert not [f for f in a.fvgs if f.meta["candle_ts"][0] == ts(0)]


def test_body_mitigation_source_ignores_wicks():
    body = SMCConfig(swing_left=2, swing_right=2, fvg_mitigation_source="body")
    f = one(analyze(FVG_BULL, cfg=body).fvgs, direction="bullish", detection_ts=ts(1))
    # bodies: row 4 low body 101.5, row 5 101.5 -> never reach the gap [100.4, 101.0]
    assert f.status_at() == "active"


def test_fvg_expires_after_max_age():
    rows = FVG_BULL[:3] + [(103.4, 103.8, 102.0, 103.0)] * 4
    cfg = SMCConfig(swing_left=2, swing_right=2, fvg_max_age_bars=3)
    f = one(analyze(rows, cfg=cfg).fvgs, direction="bullish", detection_ts=ts(1))
    assert f.status_at(close_ts(4)) == "active"
    assert f.status_at(close_ts(5)) == "expired" and f.end_ts_at() == close_ts(5)
