"""Position sizing: how many units may be bought/sold so that hitting the stop loses at most the risk budget.

Per unit of quantity (``s_in`` entry slippage, ``s_stop`` stop slippage, ``f`` fee rate):

    BUY  entry fill  = entry * (1 + s_in)         stop fill = stop * (1 - s_stop)
         loss/unit   = entry_fill * (1 + f) - stop_fill * (1 - f)
    SELL entry fill  = entry * (1 - s_in)         stop fill = stop * (1 + s_stop)
         loss/unit   = stop_fill * (1 + f) - entry_fill * (1 - f)

    quantity = floor_to_step(risk_budget / loss_per_unit), then capped by notional limits

With ``s_stop = s_in`` this is exactly the Phase 5 ``CostModel`` net return
(tested). The maximum expected loss is ``quantity x loss_per_unit`` <= budget.
It assumes the stop fills within the assumed slippage: a gap through the stop
can lose more (documented limitation).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.risk.config import Costs, InstrumentSpec
from app.risk.money import ONE, ZERO, D, RiskInputError, floor_to, s

BUY, SELL = "BUY", "SELL"
SIDES = (BUY, SELL)


def check_side(side: str) -> str:
    if side not in SIDES:
        raise RiskInputError("invalid_side", f"side must be BUY or SELL, got {side!r}")
    return side


def entry_fill(side: str, entry: Decimal, costs: Costs) -> Decimal:
    return entry * (ONE + costs.entry_slippage) if side == BUY else entry * (ONE - costs.entry_slippage)


def stop_fill(side: str, stop: Decimal, costs: Costs) -> Decimal:
    return stop * (ONE - costs.stop_slippage) if side == BUY else stop * (ONE + costs.stop_slippage)


def target_fill(side: str, target: Decimal, costs: Costs) -> Decimal:
    return target * (ONE - costs.target_slippage) if side == BUY else target * (ONE + costs.target_slippage)


def loss_per_unit(side: str, entry: Decimal, stop: Decimal, costs: Costs) -> Decimal:
    """Money lost per unit if the stop is hit, including fees and slippage on both legs."""
    f = costs.fee_rate
    e, x = entry_fill(side, entry, costs), stop_fill(side, stop, costs)
    return e * (ONE + f) - x * (ONE - f) if side == BUY else x * (ONE + f) - e * (ONE - f)


def gain_per_unit(side: str, entry: Decimal, target: Decimal, costs: Costs) -> Decimal:
    """Net money made per unit if the target is hit (exit fill includes target slippage)."""
    f = costs.fee_rate
    e, x = entry_fill(side, entry, costs), target_fill(side, target, costs)
    return x * (ONE - f) - e * (ONE + f) if side == BUY else e * (ONE - f) - x * (ONE + f)


def validate_stop_side(side: str, entry: Decimal, stop) -> Decimal:
    """Never size without a valid stop: it must exist, be positive and lie on the protective side."""
    if stop is None:
        raise RiskInputError("missing_stop_loss", "position size cannot be calculated without a stop loss")
    stop = D(stop, "stop_loss")
    if stop <= 0:
        raise RiskInputError("invalid_stop_loss", f"stop {stop} must be > 0")
    if (side == BUY and not stop < entry) or (side == SELL and not stop > entry):
        raise RiskInputError("invalid_stop_loss", f"{side} stop {stop} is on the wrong side of entry {entry}")
    return stop


@dataclass(frozen=True)
class PositionSize:
    side: str
    equity: Decimal
    entry_price: Decimal
    stop_price: Decimal
    risk_pct: Decimal
    risk_budget: Decimal              # maximum monetary risk allowed for this trade
    loss_per_unit: Decimal
    quantity: Decimal                 # multiple of the step size
    entry_fill: Decimal
    stop_fill: Decimal
    notional: Decimal                 # quantity x entry fill (exposure)
    entry_cost: Decimal               # slippage + fee paid on entry
    exit_cost_at_stop: Decimal        # slippage + fee paid when stopped out
    price_risk: Decimal               # quantity x |entry - stop|
    max_expected_loss: Decimal        # = price_risk + entry_cost + exit_cost_at_stop <= risk_budget
    limited_by: str                   # risk | max_notional | max_qty

    @property
    def risk_used_pct(self) -> Decimal:
        return self.max_expected_loss / self.equity

    def to_dict(self) -> dict:
        return {"side": self.side, "equity": s(self.equity), "entry_price": s(self.entry_price),
                "stop_price": s(self.stop_price), "risk_pct": s(self.risk_pct), "risk_budget": s(self.risk_budget),
                "loss_per_unit": s(self.loss_per_unit), "quantity": s(self.quantity),
                "entry_fill": s(self.entry_fill), "stop_fill": s(self.stop_fill), "notional": s(self.notional),
                "entry_cost": s(self.entry_cost), "exit_cost_at_stop": s(self.exit_cost_at_stop),
                "price_risk": s(self.price_risk), "max_expected_loss": s(self.max_expected_loss),
                "risk_used_pct": s(round(self.risk_used_pct, 10)), "limited_by": self.limited_by}


def size_position(*, side: str, equity, entry, stop, risk_pct, costs: Costs, spec: InstrumentSpec,
                  risk_budget=None, max_notional=None) -> PositionSize:
    """Quantity that loses at most ``min(equity x risk_pct, risk_budget)`` at the stop.

    ``max_notional`` caps the exposure (exposure limits, available balance);
    capping only lowers the risk. Raises ``RiskInputError`` with a reason code
    when no valid position exists (``invalid_account_balance``,
    ``missing_stop_loss``, ``invalid_stop_loss``, ``position_below_minimum``, ...).
    """
    check_side(side)
    equity = D(equity, "equity")
    if equity <= 0:
        raise RiskInputError("invalid_account_balance", f"equity must be > 0, got {equity}")
    entry = D(entry, "entry")
    if entry <= 0:
        raise RiskInputError("invalid_market_data", f"entry price must be > 0, got {entry}")
    stop = validate_stop_side(side, entry, stop)
    risk_pct = D(risk_pct, "risk_pct")
    if not ZERO < risk_pct < ONE:
        raise RiskInputError("invalid_config", f"risk_pct must be in (0, 1), got {risk_pct}")

    budget = equity * risk_pct
    if risk_budget is not None:
        budget = min(budget, D(risk_budget, "risk_budget"))
    if budget <= 0:
        raise RiskInputError("max_open_risk_reached", f"no risk budget left ({budget})")

    lpu = loss_per_unit(side, entry, stop, costs)
    if lpu <= 0:
        raise RiskInputError("risk_calculation_failed", f"non-positive loss per unit {lpu}")
    e_fill, x_fill = entry_fill(side, entry, costs), stop_fill(side, stop, costs)

    qty, limited_by = floor_to(budget / lpu, spec.step_size), "risk"
    if max_notional is not None:
        max_notional = D(max_notional, "max_notional")
        cap = floor_to(max(max_notional, ZERO) / (e_fill * (ONE + costs.fee_rate)), spec.step_size)
        if cap < qty:
            qty, limited_by = cap, "max_notional"
    if qty > spec.max_qty:
        qty, limited_by = floor_to(spec.max_qty, spec.step_size), "max_qty"

    notional = qty * e_fill
    if qty < spec.min_qty or notional < spec.min_notional:
        raise RiskInputError("position_below_minimum",
                             f"quantity {qty} / notional {notional:.4f} is below the instrument minimum "
                             f"(min qty {spec.min_qty}, min notional {spec.min_notional}); limited by {limited_by}")
    f = costs.fee_rate
    entry_cost = qty * abs(e_fill - entry) + qty * e_fill * f
    exit_cost = qty * abs(stop - x_fill) + qty * x_fill * f
    price_risk = qty * abs(entry - stop)
    max_loss = qty * lpu
    return PositionSize(side=side, equity=equity, entry_price=entry, stop_price=stop, risk_pct=risk_pct,
                        risk_budget=budget, loss_per_unit=lpu, quantity=qty, entry_fill=e_fill, stop_fill=x_fill,
                        notional=notional, entry_cost=entry_cost, exit_cost_at_stop=exit_cost, price_risk=price_risk,
                        max_expected_loss=max_loss, limited_by=limited_by)
