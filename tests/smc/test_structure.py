"""Swings, HH/HL/LH/LL labels, BOS and CHoCH on hand-built scenarios."""

import numpy as np
import pytest

from app.smc import SMCConfig
from app.smc.swings import pivot_indices
from tests.smc.helpers import (
    BOS_CONTINUATION, BULL_BREAK, CHOCH_BULL, EQH_SWEEP, SMALL, SYMBOL, analyze, close_ts, mirror, one, ts,
)


# ------------------------------------------------------------------ swings

def test_pivot_rule_strict_left_non_strict_right_and_leftmost_tie():
    seg = np.zeros(9, dtype="int64")
    highs = np.array([1, 2, 5, 5, 3, 2, 1, 0, 0], dtype=float)
    # bar 2 and bar 3 are equal: bar 2 qualifies (5 >= 5 on its right), bar 3 does not (5 > 5 fails on its left)
    assert pivot_indices(highs, seg, 2, 2, highs=True).tolist() == [2]
    lows = -highs
    assert pivot_indices(lows, seg, 2, 2, highs=False).tolist() == [2]


def test_pivot_window_must_not_span_a_gap():
    highs = np.array([1, 2, 5, 3, 2], dtype=float)
    assert pivot_indices(highs, np.zeros(5, dtype="int64"), 2, 2, highs=True).tolist() == [2]
    assert pivot_indices(highs, np.array([0, 0, 0, 1, 1]), 2, 2, highs=True).tolist() == []


def test_swing_confirmed_after_right_bars_with_labels():
    a = analyze(BOS_CONTINUATION)
    h1 = one(a.swings, type="swing_high", detection_ts=ts(2))
    assert h1.upper == 104.0 and h1.label is None and h1.direction == "neutral"
    assert h1.confirmation_ts == close_ts(2 + SMALL.swing_right)            # delay = right bars
    assert h1.meta["confirmation_delay_bars"] == SMALL.swing_right
    h2 = one(a.swings, type="swing_high", detection_ts=ts(10))
    assert (h2.upper, h2.label, h2.direction) == (106.8, "HH", "bullish")
    l1 = one(a.swings, type="swing_low", detection_ts=ts(5))
    l2 = one(a.swings, type="swing_low", detection_ts=ts(12))
    assert l1.upper == 101.2 and l1.label is None
    assert (l2.upper, l2.label, l2.direction) == (104.2, "HL", "bullish")


def test_lower_high_and_lower_low_labels():
    a = analyze(mirror(BOS_CONTINUATION))
    assert one(a.swings, type="swing_low", detection_ts=ts(10)).label == "LL"
    assert one(a.swings, type="swing_high", detection_ts=ts(12)).label == "LH"


# ------------------------------------------------------------- BOS / CHoCH

def _breaks(a):
    return [(o.type, o.direction, o.detection_ts, o.upper, o.meta["first_break"]) for o in a.structure]


def test_bullish_bos_first_and_continuation():
    a = analyze(BOS_CONTINUATION)
    assert _breaks(a) == [("bos", "bullish", ts(7), 104.0, True), ("bos", "bullish", ts(14), 106.8, False)]


def test_bearish_bos_first_and_continuation():
    a = analyze(mirror(BOS_CONTINUATION))
    assert _breaks(a) == [("bos", "bearish", ts(7), pytest.approx(96.0), True),
                          ("bos", "bearish", ts(14), pytest.approx(93.2), False)]


def test_bullish_choch():
    a = analyze(CHOCH_BULL)
    assert _breaks(a) == [("bos", "bearish", ts(7), pytest.approx(96.0), True),
                          ("choch", "bullish", ts(11), pytest.approx(98.8), False)]


def test_bearish_choch():
    a = analyze(mirror(CHOCH_BULL))
    assert _breaks(a) == [("bos", "bullish", ts(7), pytest.approx(104.0), True),
                          ("choch", "bearish", ts(11), pytest.approx(101.2), False)]


def test_structure_event_fields():
    a = analyze(BULL_BREAK)
    brk = one(a.structure, detection_ts=ts(7))
    d = brk.to_dict()
    assert d["symbol"] == SYMBOL and d["timeframe"] == "1h"
    assert d["type"] == "bos" and d["label"] == "BOS" and d["direction"] == "bullish"
    assert d["price_level"] == 104.0
    assert d["detection_ts"] == ts(7) and d["confirmation_ts"] == close_ts(7)
    assert d["status"] == "confirmed" and d["valid"] is True
    assert d["meta"]["swing_ts"] == ts(2) and d["meta"]["break_price"] == 104.7
    assert d["meta"]["confirmation_delay_bars"] == 0


def test_wick_beyond_swing_is_not_a_break_in_close_mode():
    """EQH_SWEEP: row 6 wicks to 103.05 above the 103.0 high, row 10 wicks to 103.3 above 103.05;
    neither closes above. Close mode: no break. Wick mode: both wicks are breaks."""
    assert analyze(EQH_SWEEP).structure == []
    wick = analyze(EQH_SWEEP, cfg=SMCConfig(swing_left=2, swing_right=2, break_mode="wick"))
    assert [(o.direction, o.detection_ts, o.upper) for o in wick.structure] == [
        ("bullish", ts(6), 103.0), ("bullish", ts(10), 103.05)]


def test_break_waits_for_swing_confirmation():
    """A close above a pivot high before the pivot is confirmed cannot be a break."""
    a = analyze(BULL_BREAK)
    swing = one(a.swings, type="swing_high", detection_ts=ts(2))
    for brk in a.structure:
        assert brk.confirmation_ts > swing.confirmation_ts


def test_trend_as_of_follows_breaks():
    a = analyze(CHOCH_BULL)
    assert a.as_of(close_ts(6)).trend is None
    assert a.as_of(close_ts(7)).trend == "bearish"
    assert a.as_of(close_ts(10)).trend == "bearish"
    assert a.as_of(close_ts(11)).trend == "bullish"


def test_tentative_swings_are_unconfirmed_and_never_used():
    a = analyze(EQH_SWEEP)
    snap = a.snapshot()
    # row 10's 103.3 high is a pivot candidate, but it needs two more bars
    tentative = [s for s in snap.tentative_swings if s["type"] == "swing_high"]
    assert tentative and all(s["status"] == "unconfirmed" for s in snap.tentative_swings)
    assert tentative[0]["detection_ts"] == ts(10)
    assert tentative[0]["confirmable_at"] == close_ts(12)
    confirmed_ids = {o.detection_ts for o in a.swings if o.type == "swing_high"}
    assert ts(10) not in confirmed_ids
    assert all(o.confirmation_ts <= snap.as_of_ts for o in a.swings)
    assert a.as_of(None).tentative_swings == []   # only the snapshot carries them
