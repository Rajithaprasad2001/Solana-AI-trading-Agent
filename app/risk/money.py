"""Exact money arithmetic for the risk engine.

All prices, quantities and amounts inside ``app.risk`` are ``Decimal``.
Floats are converted through their shortest ``repr`` (so ``0.1`` becomes
``Decimal("0.1")``, not ``0.1000000000000000055...``). NaN, infinities and
booleans are rejected. Quantities are rounded DOWN to the step size, so a
rounded position never risks more than its budget.
"""

from __future__ import annotations

import math
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, InvalidOperation

ZERO = Decimal(0)
ONE = Decimal(1)


class RiskInputError(ValueError):
    """An input the risk engine cannot use. ``code`` is a stable reason code."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


def D(value, name: str = "value") -> Decimal:
    """Convert to a finite Decimal or raise ``RiskInputError('invalid_number')``."""
    if isinstance(value, bool) or value is None:
        raise RiskInputError("invalid_number", f"{name} must be a number, got {value!r}")
    if isinstance(value, Decimal):
        d = value
    elif isinstance(value, int):
        d = Decimal(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise RiskInputError("invalid_number", f"{name} is not finite: {value!r}")
        d = Decimal(repr(float(value)))        # float(): numpy scalars repr as "np.float64(...)"
    elif isinstance(value, str):
        try:
            d = Decimal(value.strip())
        except InvalidOperation:
            raise RiskInputError("invalid_number", f"{name} is not a number: {value!r}") from None
    else:
        try:                                   # numpy scalars and similar
            return D(float(value), name)
        except (TypeError, ValueError):
            raise RiskInputError("invalid_number", f"{name} must be a number, got {type(value).__name__}") from None
    if not d.is_finite():
        raise RiskInputError("invalid_number", f"{name} is not finite: {value!r}")
    return d


def positive(value, name: str) -> Decimal:
    d = D(value, name)
    if d <= 0:
        raise RiskInputError("invalid_number", f"{name} must be > 0, got {d}")
    return d


def floor_to(value: Decimal, step: Decimal) -> Decimal:
    """Largest multiple of ``step`` that is <= value."""
    return (value / step).to_integral_value(rounding=ROUND_FLOOR) * step


def ceil_to(value: Decimal, step: Decimal) -> Decimal:
    """Smallest multiple of ``step`` that is >= value."""
    return (value / step).to_integral_value(rounding=ROUND_CEILING) * step


def is_multiple(value: Decimal, step: Decimal) -> bool:
    return (value / step) == (value / step).to_integral_value()


def s(value: Decimal | None) -> str | None:
    """Exact string for reports (no exponent for ordinary magnitudes)."""
    if value is None:
        return None
    return format(value.normalize(), "f")


def num(value: Decimal | None, places: int = 8) -> float | None:
    """Rounded float for dashboards (display only; never used in risk math)."""
    if value is None:
        return None
    return float(round(value, places))
