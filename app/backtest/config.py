"""Backtest / paper-simulation configuration: execution assumptions and account mode.

Every value is a hand-set research default, frozen in docs/BACKTEST_PROTOCOL.md
before any test-period result was seen. Costs default to the Phase 8 risk
configuration, so the simulator never fills more favourably than the risk
engine assumed when it sized the trade.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, fields

from app.risk.config import RiskConfig
from app.risk.money import D, RiskInputError

BACKTEST_ENGINE_VERSION = "backtest@1.0.0"
MODES = ("spot", "futures")
ENTRY_ORDER_TYPES = ("market", "limit")
SAME_CANDLE_POLICIES = ("stop_first",)          # the only policy: never assume the favourable order
OPPOSITE_SIGNAL_ACTIONS = ("close", "ignore")
FUNDING_MODES = ("adverse", "longs_pay")
FUNDING_HOURS_UTC = (0, 8, 16)

_R = RiskConfig()
_DECIMALS = ("initial_balance", "fee_rate", "entry_slippage", "exit_slippage", "stop_slippage", "target_slippage",
             "max_participation", "leverage", "maintenance_margin_rate", "funding_rate_8h")


@dataclass(frozen=True)
class BacktestConfig:
    mode: str = "spot"                           # spot (default) | futures (simulation only)
    symbol: str = "SOL/USDT"
    timeframe: str = "1h"
    initial_balance: object = "10000"            # quote currency (USDT)

    # costs (per side, fractions of the fill notional); defaults = Phase 8 RiskConfig
    fee_rate: object = _R.fee_rate               # taker fee on every fill (limit fills too: conservative)
    entry_slippage: object = _R.slippage_rate    # market entry
    exit_slippage: object = _R.slippage_rate     # market exit (opposite signal, time exit, end of data)
    stop_slippage: object = _R.stop_slippage_rate
    target_slippage: object = _R.target_slippage_rate

    # execution
    entry_order_type: str = "market"             # market: next candle open | limit: at the entry reference
    same_candle_policy: str = "stop_first"       # stop and target inside one candle: the stop is assumed first
    tp_trade_through_ticks: int = 1              # a target fills only if the high/low trades through it by >= 1 tick
    max_participation: object = "0.01"           # max fill = 1% of the PREVIOUS candle's volume (partial fill)
    max_positions_per_symbol: int = 1            # duplicate positions in one symbol are refused above this
    opposite_signal_action: str = "close"        # spot: a SELL closes the long; futures: closes the opposite side
    close_at_end: bool = True                    # liquidate open positions at the last close (exit costs paid)

    # futures simulation (ignored in spot mode)
    leverage: object = "2"                       # isolated margin = notional / leverage
    maintenance_margin_rate: object = "0.005"
    funding_rate_8h: object = "0.0001"           # constant (no historical funding data); 00/08/16 UTC
    funding_mode: str = "adverse"                # adverse: every position pays |rate|; longs_pay: shorts receive
    # liquidation: the whole isolated margin of the position is lost (conservative; no partial liquidation)

    def __post_init__(self) -> None:
        for name in _DECIMALS:
            object.__setattr__(self, name, D(getattr(self, name), name))
        self._validate()

    def _validate(self) -> None:
        bad = []
        if self.mode not in MODES:
            bad.append(f"mode must be one of {MODES}")
        if self.entry_order_type not in ENTRY_ORDER_TYPES:
            bad.append(f"entry_order_type must be one of {ENTRY_ORDER_TYPES}")
        if self.same_candle_policy not in SAME_CANDLE_POLICIES:
            bad.append(f"same_candle_policy must be one of {SAME_CANDLE_POLICIES}")
        if self.opposite_signal_action not in OPPOSITE_SIGNAL_ACTIONS:
            bad.append(f"opposite_signal_action must be one of {OPPOSITE_SIGNAL_ACTIONS}")
        if self.funding_mode not in FUNDING_MODES:
            bad.append(f"funding_mode must be one of {FUNDING_MODES}")
        if self.initial_balance <= 0:
            bad.append("initial_balance must be > 0")
        for name in ("fee_rate", "entry_slippage", "exit_slippage", "stop_slippage", "target_slippage",
                     "funding_rate_8h"):
            if not (0 <= getattr(self, name) < D("0.05")):
                bad.append(f"{name} must be in [0, 0.05)")
        if not (0 < self.max_participation <= 1):
            bad.append("max_participation must be in (0, 1]")
        if self.max_positions_per_symbol < 1 or self.tp_trade_through_ticks < 0:
            bad.append("max_positions_per_symbol >= 1 and tp_trade_through_ticks >= 0")
        if not (1 <= self.leverage <= 20):
            bad.append("leverage must be in [1, 20]")
        if not (0 < self.maintenance_margin_rate < 1 / self.leverage):
            bad.append("maintenance_margin_rate must be in (0, 1/leverage)")
        if bad:
            raise RiskInputError("invalid_config", "; ".join(bad))

    @property
    def is_futures(self) -> bool:
        return self.mode == "futures"

    def to_dict(self) -> dict:
        return {f.name: (str(getattr(self, f.name)) if f.name in _DECIMALS else getattr(self, f.name))
                for f in fields(self)}

    @property
    def id(self) -> str:
        body = {"engine_version": BACKTEST_ENGINE_VERSION, **self.to_dict()}
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:12]


__all__ = ["BACKTEST_ENGINE_VERSION", "BacktestConfig", "FUNDING_HOURS_UTC", "MODES"]
