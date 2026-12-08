"""Position sizing: hand-checked examples, costs, limits, invalid input, floating-point precision."""

import random
from decimal import Decimal

import numpy as np
import pytest

from app.ml.costs import CostModel
from app.risk import Costs, InstrumentSpec, RiskInputError, size_position
from app.risk.money import D, floor_to, is_multiple
from app.risk.sizing import gain_per_unit, loss_per_unit

SPEC = InstrumentSpec()
NO_COSTS = Costs("0", "0", "0", "0")
COSTS = Costs()


def size(**kw):
    args = dict(side="BUY", equity="10000", entry="100", stop="95", risk_pct="0.01", costs=NO_COSTS, spec=SPEC)
    args.update(kw)
    return size_position(**args)


def test_textbook_example_without_costs():
    z = size()                                   # risk 100 USDT, 5 USDT per unit -> 20 SOL
    assert z.risk_budget == Decimal("100") and z.quantity == Decimal("20")
    assert z.notional == Decimal("2000") and z.max_expected_loss == Decimal("100")
    assert z.entry_cost == 0 and z.exit_cost_at_stop == 0 and z.limited_by == "risk"


def test_short_example_without_costs():
    z = size(side="SELL", entry="100", stop="104")    # 4 USDT per unit -> 25 SOL
    assert z.quantity == Decimal("25") and z.max_expected_loss == Decimal("100")


def test_costs_are_included_and_the_loss_identity_holds():
    z = size(costs=COSTS)
    assert z.quantity < Decimal("20")                 # costs reduce the size
    assert z.max_expected_loss <= z.risk_budget
    assert z.max_expected_loss == z.price_risk + z.entry_cost + z.exit_cost_at_stop      # exact (Decimal)
    assert z.entry_fill == Decimal("100.05") and z.stop_fill == Decimal("94.905")
    # entry: slippage 0.05 x q + fee 0.1% of fill; exit: slippage 0.095 x q + fee 0.1% of stop fill
    q = z.quantity
    assert z.entry_cost == q * Decimal("0.05") + q * Decimal("100.05") * Decimal("0.001")
    assert z.exit_cost_at_stop == q * Decimal("0.095") + q * Decimal("94.905") * Decimal("0.001")


@pytest.mark.parametrize("side,entry,exit_", [("BUY", 100.0, 107.3), ("BUY", 100.0, 93.1),
                                               ("SELL", 100.0, 91.7), ("SELL", 150.0, 155.5)])
def test_cost_model_matches_phase5_costmodel(side, entry, exit_):
    """With equal slippage on both legs, net per-unit PnL equals the Phase 5 CostModel return."""
    c = Costs("0.001", "0.0005", "0.0005", "0.0005")
    cm = CostModel(0.001, 0.0005)
    if side == "BUY":
        ret = float(cm.long_return(entry, exit_))
        base = float(D(entry) * D("1.0005") * D("1.001"))
    else:
        ret = float(cm.short_return(entry, exit_))
        base = float(D(entry) * D("0.9995"))
    pnl = gain_per_unit(side, D(entry), D(exit_), c)
    assert float(pnl) / base == pytest.approx(ret, rel=1e-12, abs=1e-15)
    # a stop at the same price gives the same number with the opposite sign
    stop_side_ok = (side == "BUY" and exit_ < entry) or (side == "SELL" and exit_ > entry)
    if stop_side_ok:
        assert loss_per_unit(side, D(entry), D(exit_), c) == -pnl


def test_quantity_is_rounded_down_to_the_step():
    z = size(entry="100", stop="97", costs=NO_COSTS)          # 100 / 3 = 33.333...
    assert z.quantity == Decimal("33.333") and is_multiple(z.quantity, SPEC.step_size)
    assert z.max_expected_loss == Decimal("99.999") <= z.risk_budget


def test_notional_cap_limits_size_and_risk():
    z = size(stop="99.5", max_notional="5000")                # risk alone would give 200 SOL = 20,000 USDT
    assert z.limited_by == "max_notional" and z.notional <= Decimal("5000")
    assert z.max_expected_loss < z.risk_budget


def test_external_risk_budget_lowers_the_size():
    assert size(risk_budget="40").quantity == Decimal("8")


def test_position_below_instrument_minimum():
    with pytest.raises(RiskInputError) as e:
        size(equity="100", stop="50", risk_pct="0.01")           # 1 USDT risk -> 0.02 SOL = 2 USDT < 5 min notional
    assert e.value.code == "position_below_minimum"


def test_max_quantity_cap():
    spec = InstrumentSpec(max_qty="5")
    assert size(spec=spec).quantity == Decimal("5") and size(spec=spec).limited_by == "max_qty"


@pytest.mark.parametrize("stop,code", [(None, "missing_stop_loss"), ("100", "invalid_stop_loss"),
                                       ("101", "invalid_stop_loss"), ("0", "invalid_stop_loss"),
                                       ("-5", "invalid_stop_loss"), (float("nan"), "invalid_number")])
def test_never_sizes_without_a_valid_stop(stop, code):
    with pytest.raises(RiskInputError) as e:
        size(stop=stop)
    assert e.value.code == code


@pytest.mark.parametrize("equity,code", [("0", "invalid_account_balance"), ("-100", "invalid_account_balance"),
                                         (float("inf"), "invalid_number"), (None, "invalid_number"),
                                         (True, "invalid_number"), ("abc", "invalid_number")])
def test_invalid_account_balance(equity, code):
    with pytest.raises(RiskInputError) as e:
        size(equity=equity)
    assert e.value.code == code


def test_invalid_risk_pct():
    for bad in ("0", "1", "-0.01"):
        with pytest.raises(RiskInputError):
            size(risk_pct=bad)


def test_floats_are_converted_exactly_from_their_repr():
    assert D(0.1) == Decimal("0.1") and D(0.1) + D(0.2) == Decimal("0.3")
    assert D(np.float64(147.33)) == Decimal("147.33")
    z1 = size(equity=0.1 + 0.2, risk_pct=0.5, entry=0.3, stop=0.1, spec=InstrumentSpec(min_notional="0",
                                                                                     tick_size="0.0001"))
    # 0.1 + 0.2 = 0.30000000000000004 in binary; the engine keeps that exact value, never a rounding artefact
    assert z1.risk_budget == Decimal("0.30000000000000004") * Decimal("0.5")
    assert z1.max_expected_loss <= z1.risk_budget


def test_property_never_exceeds_budget_and_uses_it_fully():
    rng = random.Random(7)
    for _ in range(3000):
        side = rng.choice(["BUY", "SELL"])
        entry = D(round(rng.uniform(1, 500), 2))
        dist = D(round(rng.uniform(0.002, 0.08), 4)) * entry
        stop = floor_to(entry - dist, D("0.01")) if side == "BUY" else floor_to(entry + dist, D("0.01")) + D("0.01")
        equity = D(round(rng.uniform(500, 1_000_000), 2))
        risk = D(rng.choice(["0.0025", "0.005", "0.01", "0.02"]))
        try:
            z = size_position(side=side, equity=equity, entry=entry, stop=stop, risk_pct=risk, costs=COSTS, spec=SPEC)
        except RiskInputError as exc:
            assert exc.code == "position_below_minimum"
            continue
        assert z.max_expected_loss <= z.risk_budget
        assert is_multiple(z.quantity, SPEC.step_size)
        if z.limited_by == "risk":                    # one more step would exceed the budget
            assert (z.quantity + SPEC.step_size) * z.loss_per_unit > z.risk_budget
        assert z.max_expected_loss == z.price_risk + z.entry_cost + z.exit_cost_at_stop
