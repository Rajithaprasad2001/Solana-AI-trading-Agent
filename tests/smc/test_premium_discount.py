"""Dealing range from confirmed swings; equilibrium, premium and discount."""

import pytest

from app.smc.premium_discount import zone_of
from app.smc.types import SMCObject
from tests.smc.helpers import EQH_SWEEP, analyze, close_ts


def _range(high, low):
    return SMCObject(id="r", type="dealing_range", symbol="S", timeframe="1h", direction="neutral",
                     detection_ts=0, confirmation_ts=0, upper=high, lower=low, initial_status="active")


def test_range_uses_only_confirmed_swings():
    a = analyze(EQH_SWEEP)
    assert a.as_of(close_ts(5)).dealing_range is None          # swing low 101.0 confirmed only at row 6
    v6 = a.as_of(close_ts(6))
    assert (v6.dealing_range.upper, v6.dealing_range.lower) == (103.0, 101.0)
    assert v6.dealing_range.meta["equilibrium"] == pytest.approx(102.0)
    assert v6.dealing_range.meta["premium_zone"] == [pytest.approx(102.0), 103.0]
    assert v6.dealing_range.meta["discount_zone"] == [101.0, pytest.approx(102.0)]


def test_premium_then_discount_then_premium():
    a = analyze(EQH_SWEEP)
    v6, v8, v10 = (a.as_of(close_ts(r)) for r in (6, 8, 10))
    assert v6.zone["zone"] == "premium" and v6.zone["position_pct"] == pytest.approx(75.0)   # close 102.5
    assert (v8.dealing_range.upper, v8.dealing_range.lower) == (103.05, 101.0)                  # new swing high
    assert v8.zone["zone"] == "discount"                                                       # close 101.5
    assert v10.dealing_range.lower == 101.3 and v10.zone["zone"] == "premium"                  # close 102.8


def test_previous_range_superseded_at_update():
    a = analyze(EQH_SWEEP)
    first = a.dealing_ranges[0]
    assert first.status_at(close_ts(7)) == "active"
    assert first.status_at(close_ts(8)) == "superseded"


@pytest.mark.parametrize("price,zone", [
    (111.0, "above_range"), (89.0, "below_range"), (110.0, "premium"), (90.0, "discount"),
    (100.0, "equilibrium"), (100.99, "equilibrium"), (106.0, "premium"), (94.0, "discount"),
])
def test_zone_of(price, zone):
    assert zone_of(price, _range(110.0, 90.0), 0.05)["zone"] == zone


def test_inverted_or_missing_range_is_undefined():
    assert zone_of(100.0, None, 0.05)["zone"] == "undefined"
    assert zone_of(100.0, _range(99.0, 101.0), 0.05)["zone"] == "undefined"
