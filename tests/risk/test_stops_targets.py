"""Stop-loss methods and validation; take-profit targets, net R:R and partial take-profits."""

from decimal import Decimal

import pytest

from app.risk import Costs, InstrumentSpec, RiskConfig, RiskInputError
from app.risk.money import D
from app.risk.sizing import gain_per_unit, target_fill
from app.risk.stops import (atr_stop, order_block_stop, round_stop, stop_from_view, structure_stop, swing_stop,
                            tighten_stop, validate_stop)
from app.risk.targets import gross_rr, net_rr, plan_take_profits, rr_ladder, rr_target_price, validate_target
from tests.risk.helpers import HOUR, T0, invalidated, obj, view

CFG = RiskConfig()
SPEC = InstrumentSpec()
TICK = SPEC.tick_size
COSTS = Costs()
NO_COSTS = Costs("0", "0", "0", "0")


# ------------------------------------------------------------------ stops

def test_atr_stop_both_sides_and_rounding_away_from_entry():
    b = atr_stop("BUY", "100", "1.234", "2", TICK)
    assert b.raw_price == Decimal("97.532") and b.price == Decimal("97.53")
    s = atr_stop("SELL", "100", "1.234", "2", TICK)
    assert s.raw_price == Decimal("102.468") and s.price == Decimal("102.47")
    assert round_stop("BUY", Decimal("97.539"), TICK) == Decimal("97.53")     # farther, never closer
    with pytest.raises(RiskInputError) as e:
        atr_stop("BUY", "100", None, "2", TICK)
    assert e.value.code == "atr_unavailable"


def test_swing_stop_uses_latest_confirmed_swing_below_entry():
    v = view(swings=[obj("swing_low", 94.0, T0 - 30 * HOUR, T0 - 25 * HOUR),
                     obj("swing_low", 96.5, T0 - 10 * HOUR, T0 - 5 * HOUR),
                     obj("swing_low", 101.0, T0 - 4 * HOUR, T0 - 2 * HOUR)])     # above entry: ignored
    st = swing_stop("BUY", "100", v, CFG, TICK)
    assert st.reference["price"] == 96.5 and st.price == Decimal("96.1")        # 96.5 - 0.2 x 2.0
    sh = swing_stop("SELL", "100", view(swings=[obj("swing_high", 103.0, T0 - 9 * HOUR, T0 - 4 * HOUR)]), CFG, TICK)
    assert sh.price == Decimal("103.4")


def test_structure_stop_uses_the_low_that_defends_the_break():
    broken = T0 - 40 * HOUR
    brk = obj("bos", 102.0, T0 - 6 * HOUR, T0 - 5 * HOUR, direction="bullish", swing_ts=broken)
    v = view(swings=[obj("swing_low", 90.0, T0 - 60 * HOUR, T0 - 55 * HOUR),    # before the broken swing
                     obj("swing_low", 95.0, T0 - 30 * HOUR, T0 - 25 * HOUR),    # lowest in the leg
                     obj("swing_low", 97.0, T0 - 15 * HOUR, T0 - 10 * HOUR)], last_break=brk)
    st = structure_stop("BUY", "100", v, CFG, TICK)
    assert st.reference["price"] == 95.0 and st.price == Decimal("94.6")
    with pytest.raises(RiskInputError) as e:                     # a SELL needs a bearish break
        structure_stop("SELL", "100", v, CFG, TICK)
    assert e.value.code == "invalid_structure_level"


def test_order_block_stop_and_invalidated_order_block_is_rejected():
    live = obj("order_block", 99.0, T0 - 20 * HOUR, T0 - 18 * HOUR, direction="bullish", lower=97.0)
    st = order_block_stop("BUY", "100", view(order_blocks=[live]), CFG, TICK)
    assert st.price == Decimal("96.6") and st.reference["status"] == "active"
    dead = obj("order_block", 99.0, T0 - 20 * HOUR, T0 - 18 * HOUR, direction="bullish", lower=97.0,
               transitions=invalidated(T0 - 3 * HOUR))
    with pytest.raises(RiskInputError) as e:
        order_block_stop("BUY", "100", view(order_blocks=[dead]), CFG, TICK)
    assert e.value.code == "invalid_structure_level" and "invalidated" in e.value.detail


def test_breached_structural_level_is_rejected():
    v = view(swings=[obj("swing_low", 96.5, T0 - 10 * HOUR, T0 - 5 * HOUR)], last_close=96.0)  # price already below
    with pytest.raises(RiskInputError) as e:
        swing_stop("BUY", "100", v, CFG, TICK)
    assert e.value.code == "invalid_structure_level"


def test_stop_method_needs_a_view():
    with pytest.raises(RiskInputError) as e:
        stop_from_view("swing", "BUY", "100", None, CFG, TICK)
    assert e.value.code == "stop_method_unavailable"
    assert stop_from_view("atr", "BUY", "100", None, CFG, TICK, atr="1").price == Decimal("98")


@pytest.mark.parametrize("side,stop,kw,code", [
    ("BUY", "101", {}, "invalid_stop_loss"), ("SELL", "99", {}, "invalid_stop_loss"),
    ("BUY", "100", {}, "invalid_stop_loss"), ("BUY", "-1", {}, "invalid_stop_loss"),
    ("BUY", None, {}, "missing_stop_loss"),
    ("BUY", "99.9", {}, "stop_too_tight"), ("BUY", "90", {}, "stop_too_wide"),
    ("BUY", "95", {"atr": "1"}, "stop_too_wide"), ("BUY", "99.5", {"atr": "4"}, "stop_too_tight"),
    ("BUY", "97", {"market_price": "96.9"}, "stop_already_breached"),
    ("SELL", "103", {"market_price": "103"}, "stop_already_breached"),
])
def test_stop_validation_codes(side, stop, kw, code):
    assert code in {c for c, _ in validate_stop(side, "100", stop, CFG, **kw)}


def test_valid_stop_has_no_issues():
    assert validate_stop("BUY", "100", "96", CFG, atr="2", market_price="100") == []
    assert validate_stop("SELL", "100", "104", CFG, atr="2", market_price="100") == []


def test_stops_are_never_widened():
    assert tighten_stop("BUY", "95", "97", market_price="100") == Decimal("97")
    assert tighten_stop("SELL", "105", "103.333", market_price="100", tick=TICK) == Decimal("103.34")
    for side, cur, new in (("BUY", "95", "94"), ("SELL", "105", "106")):
        with pytest.raises(RiskInputError) as e:
            tighten_stop(side, cur, new, market_price="100")
        assert e.value.code == "stop_widening_forbidden"
    with pytest.raises(RiskInputError) as e:                    # cannot tighten past the market
        tighten_stop("BUY", "95", "100.5", market_price="100")
    assert e.value.code == "invalid_stop_loss"


# ---------------------------------------------------------------- targets

@pytest.mark.parametrize("side,stop", [("BUY", "96"), ("SELL", "104"), ("BUY", "99.3"), ("SELL", "100.81")])
@pytest.mark.parametrize("rr", ["1.5", "2", "3"])
def test_rr_targets_are_net_of_costs(side, stop, rr):
    tp = rr_target_price(side, "100", stop, rr, COSTS, TICK)
    got = net_rr(side, "100", stop, tp, COSTS)
    assert got >= D(rr)                                          # rounded away: the stated R:R is a floor
    one_tick_less = tp - TICK if side == "BUY" else tp + TICK
    assert net_rr(side, "100", stop, one_tick_less, COSTS) < D(rr)
    assert gross_rr("100", stop, tp) > got                       # costs make net worse than gross


def test_without_costs_net_equals_gross():
    tp = rr_target_price("BUY", "100", "96", "2", NO_COSTS)
    assert tp == Decimal("108") and net_rr("BUY", "100", "96", tp, NO_COSTS) == Decimal("2")


def test_target_fill_is_worse_than_the_target_price():
    assert target_fill("BUY", D("110"), COSTS) == Decimal("109.945")
    assert target_fill("SELL", D("90"), COSTS) == Decimal("90.045")
    assert gain_per_unit("BUY", D("100"), D("100.2"), COSTS) < 0          # a tiny target loses money after costs


def test_research_ladder():
    ladder = rr_ladder("BUY", "150", "146.5", CFG.rr_research_set, COSTS, TICK)
    assert [x["rr_net_target"] for x in ladder] == ["1.5", "2", "3"]
    prices = [D(x["price"]) for x in ladder]
    assert prices == sorted(prices) and all(D(x["net_rr"]) >= D(x["rr_net_target"]) for x in ladder)


@pytest.mark.parametrize("side,target,code", [
    ("BUY", "99", "invalid_take_profit"), ("SELL", "101", "invalid_take_profit"), ("BUY", None, "invalid_take_profit"),
    ("BUY", "100.2", "invalid_take_profit"), ("BUY", "104", "risk_reward_below_minimum")])
def test_target_validation_codes(side, target, code):
    stop = "96" if side == "BUY" else "104"
    assert code in {c for c, _ in validate_target(side, "100", stop, target, COSTS, "1.5")}


def test_partial_take_profits():
    levels = plan_take_profits("BUY", "100", "96", "10.001", [("1.5", "0.5"), ("3", "0.5")], COSTS, SPEC)
    assert [lv.quantity for lv in levels] == [Decimal("5"), Decimal("5.001")]      # remainder on the last level
    assert sum(lv.quantity for lv in levels) == Decimal("10.001")
    assert levels[0].price < levels[1].price and all(lv.expected_net_gain > 0 for lv in levels)
    with pytest.raises(RiskInputError) as e:
        plan_take_profits("BUY", "100", "96", "0.06", [("1.5", "0.5"), ("3", "0.5")], COSTS, SPEC)
    assert e.value.code == "partial_below_minimum"
    with pytest.raises(RiskInputError):
        plan_take_profits("BUY", "100", "96", "1", [("1.5", "0.6"), ("3", "0.6")], COSTS, SPEC)


def test_partial_config_validation():
    with pytest.raises(RiskInputError):
        RiskConfig(partial_take_profits=(("2", "0.5"), ("1.5", "0.5")))       # not increasing
    with pytest.raises(RiskInputError):
        RiskConfig(partial_take_profits=(("1.5", "0.3"), ("3", "0.3")))       # fractions != 1
    assert RiskConfig(partial_take_profits=(("1.5", "0.5"), ("3", "0.5"))).partial_take_profits
