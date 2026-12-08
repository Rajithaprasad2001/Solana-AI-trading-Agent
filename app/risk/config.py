"""Risk configuration and instrument specifications.

Every limit is a hand-set **research default**, not an optimised or proven
setting. None was chosen or tuned on historical (test-period) profitability.
Ratios are fractions of account equity (``0.01`` = 1%). See
``docs/RISK_CONFIG.md`` for each field.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, fields

from app.risk.money import ZERO, D, RiskInputError

RISK_ENGINE_VERSION = "risk@1.0.0"
STOP_METHODS = ("signal", "atr", "swing", "structure", "order_block")
TAKE_PROFIT_MODES = ("signal", "rr")
HOUR_MS = 3_600_000


def _decimal_fields(obj, names) -> None:
    for name in names:
        object.__setattr__(obj, name, D(getattr(obj, name), name))


@dataclass(frozen=True)
class InstrumentSpec:
    """Trading rules of one instrument.

    Defaults are Binance spot SOL/USDT filters (PRICE_FILTER tick 0.01,
    LOT_SIZE step 0.001, NOTIONAL min 5 USDT) as research values. Re-check them
    against the exchange's public ``exchangeInfo`` before relying on them.
    ``allow_short``: a SELL with no position is a short; that needs a margin or
    perpetual venue. Borrow and funding costs are not modelled (paper research only).
    """
    symbol: str = "SOL/USDT"
    base: str = "SOL"
    quote: str = "USDT"
    tick_size: object = "0.01"
    step_size: object = "0.001"
    min_qty: object = "0.001"
    max_qty: object = "9000000"
    min_notional: object = "5"
    contract_size: object = "1"          # base units per quantity unit (spot: 1)
    allow_short: bool = True

    def __post_init__(self) -> None:
        _decimal_fields(self, ("tick_size", "step_size", "min_qty", "max_qty", "min_notional", "contract_size"))
        for name in ("tick_size", "step_size", "min_qty", "max_qty", "contract_size"):
            if getattr(self, name) <= 0:
                raise RiskInputError("invalid_config", f"{self.symbol}: {name} must be > 0")
        if self.min_notional < 0 or self.max_qty < self.min_qty:
            raise RiskInputError("invalid_config", f"{self.symbol}: inconsistent size limits")

    def to_dict(self) -> dict:
        return {f.name: (str(getattr(self, f.name)) if not isinstance(getattr(self, f.name), (bool, str))
                         else getattr(self, f.name)) for f in fields(self)}


DEFAULT_SPECS = {"SOL/USDT": InstrumentSpec()}

_RATIO_FIELDS = (
    "risk_per_trade_pct", "max_daily_loss_pct", "max_drawdown_pct", "max_total_open_risk_pct",
    "max_symbol_exposure_pct", "max_gross_exposure_pct", "fee_rate", "slippage_rate", "stop_slippage_rate",
    "target_slippage_rate", "min_stop_pct", "max_stop_pct", "max_entry_deviation_pct",
)
_NUMBER_FIELDS = ("max_stop_atr", "min_stop_atr", "atr_stop_multiple", "structure_buffer_atr", "rr_target", "min_net_rr")


@dataclass(frozen=True)
class RiskConfig:
    # --- capital limits (research defaults from the Phase 8 brief)
    risk_per_trade_pct: object = "0.01"         # 1% of equity lost if the stop is hit (incl. costs)
    max_daily_loss_pct: object = "0.03"         # 3% below the UTC day's starting equity -> halt for the day
    max_drawdown_pct: object = "0.10"           # 10% below peak equity -> halt (manual resume)
    # --- portfolio limits
    max_open_positions: int = 3
    max_total_open_risk_pct: object = "0.03"    # sum of open risk incl. the new trade
    max_symbol_exposure_pct: object = "1.0"     # notional in one symbol / equity
    max_gross_exposure_pct: object = "1.0"      # total notional / equity (1.0 = no leverage)
    # --- loss streak and cooldown
    max_consecutive_losses: int = 3
    loss_streak_cooldown_ms: int = 24 * HOUR_MS
    cooldown_after_loss_ms: int = 1 * HOUR_MS   # one 1h candle after any losing trade
    # --- costs (same fee/slippage as the Phase 5 CostModel; stops assumed to slip more)
    fee_rate: object = "0.001"
    slippage_rate: object = "0.0005"            # entry
    stop_slippage_rate: object = "0.001"        # a stop is a market exit in a falling/rising market
    target_slippage_rate: object = "0.0005"     # a target is not assumed to fill at its exact price
    # --- stop loss
    stop_method: str = "signal"                 # signal | atr | swing | structure | order_block
    atr_stop_multiple: object = "2.0"
    structure_buffer_atr: object = "0.2"
    min_stop_pct: object = "0.002"              # stop distance / entry
    max_stop_pct: object = "0.08"
    min_stop_atr: object = "0.25"
    max_stop_atr: object = "4.0"
    # --- take profit
    take_profit_mode: str = "signal"            # signal (structural target) | rr (rr_target x risk, net of costs)
    rr_target: object = "2.0"
    rr_research_set: tuple = ("1.5", "2", "3")
    partial_take_profits: tuple = ()            # e.g. (("1.5", "0.5"), ("3", "0.5")): (net R:R, fraction)
    min_net_rr: object = "1.5"
    # --- market data / signal freshness
    max_price_age_ms: int = 65 * 60_000         # the newest data is the last closed 1h candle (+5 min)
    max_entry_deviation_pct: object = "0.01"    # |market price - signal entry| / entry
    # --- bookkeeping
    recent_decisions: int = 200

    def __post_init__(self) -> None:
        _decimal_fields(self, _RATIO_FIELDS + _NUMBER_FIELDS)
        object.__setattr__(self, "rr_research_set", tuple(D(x, "rr_research_set") for x in self.rr_research_set))
        object.__setattr__(self, "partial_take_profits",
                           tuple((D(r, "partial rr"), D(f, "partial fraction")) for r, f in self.partial_take_profits))
        self._validate()

    def _validate(self) -> None:
        err = []
        for name in _RATIO_FIELDS:
            v = getattr(self, name)
            if v < 0:
                err.append(f"{name} must be >= 0")
        for name in ("risk_per_trade_pct", "max_daily_loss_pct", "max_drawdown_pct", "max_total_open_risk_pct"):
            if not ZERO < getattr(self, name) < 1:
                err.append(f"{name} must be in (0, 1)")
        if self.risk_per_trade_pct > D("0.05"):
            err.append("risk_per_trade_pct above 5% is refused")
        if self.risk_per_trade_pct > self.max_total_open_risk_pct:
            err.append("risk_per_trade_pct must not exceed max_total_open_risk_pct")
        if self.risk_per_trade_pct > self.max_daily_loss_pct:
            err.append("risk_per_trade_pct must not exceed max_daily_loss_pct")
        if self.max_gross_exposure_pct <= 0 or self.max_symbol_exposure_pct <= 0:
            err.append("exposure limits must be > 0")
        if self.max_gross_exposure_pct > 1:
            err.append("leverage (max_gross_exposure_pct > 1) is not supported")
        for name in ("fee_rate", "slippage_rate", "stop_slippage_rate", "target_slippage_rate"):
            if getattr(self, name) >= D("0.05"):
                err.append(f"{name} must be < 5%")
        if self.max_open_positions < 1 or self.max_consecutive_losses < 1:
            err.append("max_open_positions and max_consecutive_losses must be >= 1")
        if min(self.loss_streak_cooldown_ms, self.cooldown_after_loss_ms, self.max_price_age_ms) < 0:
            err.append("durations must be >= 0")
        if self.stop_method not in STOP_METHODS:
            err.append(f"stop_method must be one of {STOP_METHODS}")
        if self.take_profit_mode not in TAKE_PROFIT_MODES:
            err.append(f"take_profit_mode must be one of {TAKE_PROFIT_MODES}")
        if not ZERO <= self.min_stop_pct < self.max_stop_pct < 1:
            err.append("need 0 <= min_stop_pct < max_stop_pct < 1")
        if not ZERO <= self.min_stop_atr < self.max_stop_atr:
            err.append("need 0 <= min_stop_atr < max_stop_atr")
        if self.atr_stop_multiple <= 0 or self.structure_buffer_atr < 0:
            err.append("atr_stop_multiple must be > 0 and structure_buffer_atr >= 0")
        if self.rr_target <= 0 or self.min_net_rr <= 0 or any(r <= 0 for r in self.rr_research_set):
            err.append("risk/reward targets must be > 0")
        if self.partial_take_profits:
            if sum(f for _, f in self.partial_take_profits) != 1:
                err.append("partial_take_profits fractions must sum to exactly 1")
            if any(f <= 0 for _, f in self.partial_take_profits) or any(r <= 0 for r, _ in self.partial_take_profits):
                err.append("partial_take_profits need positive R:R and fractions")
            rrs = [r for r, _ in self.partial_take_profits]
            if rrs != sorted(rrs) or len(set(rrs)) != len(rrs):
                err.append("partial_take_profits must have strictly increasing R:R")
        if self.recent_decisions < 1:
            err.append("recent_decisions must be >= 1")
        if err:
            raise RiskInputError("invalid_config", "; ".join(err))

    def to_dict(self) -> dict:
        out = {}
        for f in fields(self):
            v = getattr(self, f.name)
            if f.name == "rr_research_set":
                v = [str(x) for x in v]
            elif f.name == "partial_take_profits":
                v = [[str(r), str(fr)] for r, fr in v]
            elif not isinstance(v, (bool, int, str)):
                v = str(v)
            out[f.name] = v
        return out

    @property
    def id(self) -> str:
        return hashlib.sha256(json.dumps(self.to_dict(), sort_keys=True).encode()).hexdigest()[:12]


@dataclass(frozen=True)
class Costs:
    """Per-side cost assumptions used by sizing and targets (all Decimal fractions)."""
    fee_rate: object = "0.001"
    entry_slippage: object = "0.0005"
    stop_slippage: object = "0.001"
    target_slippage: object = "0.0005"

    def __post_init__(self) -> None:
        _decimal_fields(self, ("fee_rate", "entry_slippage", "stop_slippage", "target_slippage"))
        for name in ("fee_rate", "entry_slippage", "stop_slippage", "target_slippage"):
            if not ZERO <= getattr(self, name) < D("0.05"):
                raise RiskInputError("invalid_config", f"{name} must be in [0, 0.05)")

    @classmethod
    def from_config(cls, cfg: RiskConfig) -> Costs:
        return cls(cfg.fee_rate, cfg.slippage_rate, cfg.stop_slippage_rate, cfg.target_slippage_rate)

    def to_dict(self) -> dict:
        return {"fee_rate": str(self.fee_rate), "entry_slippage": str(self.entry_slippage),
                "stop_slippage": str(self.stop_slippage), "target_slippage": str(self.target_slippage)}
