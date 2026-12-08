"""Take-profit engine: targets from a risk/reward multiple, net of fees and slippage.

**Net** risk/reward = net gain per unit at the target / net loss per unit at the stop,
with fees on both legs, entry slippage, stop slippage and target slippage
(``app.risk.sizing``). The target exit fill is assumed WORSE than the target price
by ``target_slippage``: a target is not assumed to fill at its exact price.
The Phase 9 paper broker must also require price to trade through a target,
not just touch it.

``rr_target_price`` solves for the price whose net R:R equals ``rr``:

    BUY   tp = (rr x L + entry_fill x (1 + f)) / ((1 - s_t) x (1 - f))
    SELL  tp = (entry_fill x (1 - f) - rr x L) / ((1 + s_t) x (1 + f))

where L = net loss per unit at the stop. Computed targets are rounded AWAY from
entry to the tick (the stated net R:R is then a floor). A structural target
from a signal is rounded TOWARD entry (it must be reachable).

Research R:R set: 1:1.5, 1:2, 1:3 (``RiskConfig.rr_research_set``). These are
hand-set research values, not optimised ones.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.risk.config import Costs, InstrumentSpec
from app.risk.money import ONE, ZERO, D, RiskInputError, ceil_to, floor_to, s
from app.risk.sizing import BUY, SELL, check_side, entry_fill, gain_per_unit, loss_per_unit, target_fill


def round_target_away(side: str, price: Decimal, tick: Decimal) -> Decimal:
    return ceil_to(price, tick) if side == BUY else floor_to(price, tick)


def round_target_toward(side: str, price: Decimal, tick: Decimal) -> Decimal:
    return floor_to(price, tick) if side == BUY else ceil_to(price, tick)


def net_rr(side: str, entry, stop, target, costs: Costs) -> Decimal:
    entry, stop, target = D(entry, "entry"), D(stop, "stop"), D(target, "target")
    loss = loss_per_unit(side, entry, stop, costs)
    if loss <= 0:
        raise RiskInputError("risk_calculation_failed", f"non-positive loss per unit {loss}")
    return gain_per_unit(side, entry, target, costs) / loss


def gross_rr(entry, stop, target) -> Decimal:
    entry, stop, target = D(entry, "entry"), D(stop, "stop"), D(target, "target")
    return abs(target - entry) / abs(entry - stop)


def rr_target_price(side: str, entry, stop, rr, costs: Costs, tick=None) -> Decimal:
    check_side(side)
    entry, stop, rr = D(entry, "entry"), D(stop, "stop"), D(rr, "rr")
    if rr <= 0:
        raise RiskInputError("invalid_take_profit", f"R:R must be > 0, got {rr}")
    f, st = costs.fee_rate, costs.target_slippage
    L, ef = loss_per_unit(side, entry, stop, costs), entry_fill(side, entry, costs)
    if L <= 0:
        raise RiskInputError("risk_calculation_failed", f"non-positive loss per unit {L}")
    if side == BUY:
        tp = (rr * L + ef * (ONE + f)) / ((ONE - st) * (ONE - f))
    else:
        tp = (ef * (ONE - f) - rr * L) / ((ONE + st) * (ONE + f))
    if tp <= 0:
        raise RiskInputError("invalid_take_profit", f"a {rr} R:R target for this SELL would be <= 0 ({tp})")
    return round_target_away(side, tp, D(tick)) if tick is not None else tp


def rr_ladder(side: str, entry, stop, rrs, costs: Costs, tick=None) -> list[dict]:
    """Targets for each research R:R (default 1.5, 2, 3) with gross and net R:R."""
    out = []
    for rr in rrs:
        tp = rr_target_price(side, entry, stop, rr, costs, tick)
        out.append({"rr_net_target": s(D(rr)), "price": s(tp), "gross_rr": s(round(gross_rr(entry, stop, tp), 6)),
                    "net_rr": s(round(net_rr(side, entry, stop, tp, costs), 6)),
                    "expected_exit_fill": s(target_fill(side, tp, costs))})
    return out


def validate_target(side: str, entry, stop, target, costs: Costs, min_net_rr) -> list[tuple[str, str]]:
    if target is None:
        return [("invalid_take_profit", "no take-profit level")]
    entry, target = D(entry, "entry"), D(target, "target")
    if target <= 0 or (side == BUY and not target > entry) or (side == SELL and not target < entry):
        return [("invalid_take_profit", f"{side} target {target} is not on the profit side of entry {entry}")]
    if gain_per_unit(side, entry, target, costs) <= 0:
        return [("invalid_take_profit", f"target {target} does not cover fees and slippage")]
    rr = net_rr(side, entry, stop, target, costs)
    if rr < D(min_net_rr):
        return [("risk_reward_below_minimum", f"net R:R {rr:.4f} < minimum {D(min_net_rr)} (after costs)")]
    return []


@dataclass(frozen=True)
class TakeProfitLevel:
    rr: Decimal | None                  # net R:R the level was computed for (None: structural target)
    price: Decimal
    fraction: Decimal
    quantity: Decimal
    expected_exit_fill: Decimal
    expected_net_gain: Decimal          # quantity x net gain per unit at this level

    def to_dict(self) -> dict:
        return {"rr": s(self.rr), "price": s(self.price), "fraction": s(self.fraction), "quantity": s(self.quantity),
                "expected_exit_fill": s(self.expected_exit_fill), "expected_net_gain": s(self.expected_net_gain)}


def plan_take_profits(side: str, entry, stop, quantity, levels, costs: Costs, spec: InstrumentSpec
                      ) -> list[TakeProfitLevel]:
    """Split ``quantity`` over (net R:R, fraction) levels. Quantities are floored to the step;
    the last level takes the remainder. Every part must meet the instrument minimums."""
    check_side(side)
    entry, stop, quantity = D(entry, "entry"), D(stop, "stop"), D(quantity, "quantity")
    levels = [(D(r, "rr"), D(f, "fraction")) for r, f in levels]
    if not levels or sum(f for _, f in levels) != 1 or any(f <= 0 for _, f in levels):
        raise RiskInputError("invalid_take_profit", "partial take-profit fractions must be > 0 and sum to 1")
    out, left = [], quantity
    for i, (rr, frac) in enumerate(levels):
        q = left if i == len(levels) - 1 else floor_to(quantity * frac, spec.step_size)
        left -= q
        tp = rr_target_price(side, entry, stop, rr, costs, spec.tick_size)
        fill = target_fill(side, tp, costs)
        if q < spec.min_qty or q * fill < spec.min_notional:
            raise RiskInputError("partial_below_minimum",
                                 f"take-profit part {i + 1} ({q} @ {tp}) is below the instrument minimum")
        out.append(TakeProfitLevel(rr, tp, frac, q, fill, q * gain_per_unit(side, entry, tp, costs)))
    if sum(x.quantity for x in out) != quantity or left != ZERO:
        raise RiskInputError("risk_calculation_failed", "partial quantities do not add up to the position")
    return out


__all__ = ["BUY", "SELL", "TakeProfitLevel", "gross_rr", "net_rr", "plan_take_profits", "rr_ladder",
           "rr_target_price", "round_target_away", "round_target_toward", "validate_target"]
