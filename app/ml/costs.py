"""Transaction-cost model shared by label generation and trading evaluation.

Fills are adverse by ``slippage_rate`` and pay ``fee_rate`` on notional on
both legs. Returns are net, relative to the entry notional.

    long:  buy at open*(1+s), pay fee  ->  sell at close*(1-s), pay fee
    short: sell at open*(1-s), pay fee ->  buy back at close*(1+s), pay fee

Short positions assume a margin/perpetual venue; borrow/funding costs are
not modelled (documented limitation, small vs. fees at a 6h horizon).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass

import numpy as np


@dataclass(frozen=True)
class CostModel:
    fee_rate: float = 0.001        # Binance spot taker fee per side (0.10%)
    slippage_rate: float = 0.0005  # adverse fill per side (0.05%)

    def __post_init__(self) -> None:
        if not (0 <= self.fee_rate < 0.05 and 0 <= self.slippage_rate < 0.05):
            raise ValueError("fee_rate and slippage_rate must be in [0, 0.05)")

    def long_return(self, entry_open, exit_close):
        """Net return of a long: buy at ``entry_open``, sell at ``exit_close``."""
        f, s = self.fee_rate, self.slippage_rate
        entry = np.asarray(entry_open, dtype="float64") * (1 + s)
        exit_ = np.asarray(exit_close, dtype="float64") * (1 - s)
        return exit_ * (1 - f) / (entry * (1 + f)) - 1.0

    def short_return(self, entry_open, exit_close):
        """Net return of a short, relative to the entry notional."""
        f, s = self.fee_rate, self.slippage_rate
        entry = np.asarray(entry_open, dtype="float64") * (1 - s)
        exit_ = np.asarray(exit_close, dtype="float64") * (1 + s)
        return (entry * (1 - f) - exit_ * (1 + f)) / entry

    @property
    def round_trip_cost(self) -> float:
        """Approximate total cost of entering and exiting (for reporting)."""
        return 2 * (self.fee_rate + self.slippage_rate)

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def id(self) -> str:
        return hashlib.sha256(json.dumps(self.to_dict(), sort_keys=True).encode()).hexdigest()[:10]
