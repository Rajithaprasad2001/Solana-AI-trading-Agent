"""Phase 8 integration contract: a signal reaches paper execution ONLY through risk validation.

    Signal ──► SignalValidator (structure, expiry, drift)       app.signals.validation
           ──► RiskValidator.evaluate(...) -> RiskDecision      implemented in Phase 8 (independent)
           ──► PaperOrderIntent.from_approval(...)               paper only; raises unless approved

Phase 7 ships the contract and its guards, but no RiskValidator implementation
and no executor. ``PaperOrderIntent`` cannot be built from a Signal alone: it
needs an approved ``RiskDecision`` bound to that exact signal (id + content
hash), the signal must still pass ``SignalValidator`` at that moment, and the
size comes from the risk decision, never from the signal. There is no real-
exchange path anywhere: the intent is for the paper broker (Phase 9).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from app.signals.types import Signal
from app.signals.validation import SignalValidator


class ExecutionBlocked(RuntimeError):
    """Raised when something tries to turn a signal into an order without valid risk approval."""


@dataclass(frozen=True)
class AccountState:
    """What the risk validator needs to know about the (paper) account."""
    equity: float
    open_positions: int = 0
    open_risk: float = 0.0              # sum of money at risk in open positions
    realized_pnl_today: float = 0.0
    currency: str = "USDT"


@dataclass(frozen=True)
class RiskDecision:
    signal_id: str
    signal_hash: str                    # content hash of the exact signal evaluated
    approved: bool
    validator: str                      # name/version of the risk validator
    decided_at_ms: int
    reasons: tuple = ()
    quantity: float | None = None       # base units, set only when approved
    risk_amount: float | None = None    # money lost if the stop is hit
    checks: dict = field(default_factory=dict)


@runtime_checkable
class RiskValidator(Protocol):
    """Implemented by the Phase 8 risk engine. Must be independent of the signal engine's rules."""

    name: str

    def evaluate(self, signal: Signal, *, account: AccountState, now_ms: int,
                 market_price: float) -> RiskDecision: ...


@dataclass(frozen=True)
class PaperOrderIntent:
    """A request to the PAPER broker. Never sent to an exchange."""
    signal_id: str
    signal_hash: str
    symbol: str
    side: str                           # BUY | SELL
    quantity: float
    entry_reference: float
    stop_loss: float
    take_profit: float
    created_at_ms: int
    risk_validator: str
    mode: str = "paper"

    @classmethod
    def from_approval(cls, signal: Signal, decision: RiskDecision, *, now_ms: int, market_price: float,
                      validator: SignalValidator | None = None) -> PaperOrderIntent:
        if not isinstance(decision, RiskDecision) or not decision.approved:
            raise ExecutionBlocked("no approved risk decision: signals are not orders")
        if decision.signal_id != signal.signal_id or decision.signal_hash != signal.content_hash:
            raise ExecutionBlocked("the risk decision was made for a different (or modified) signal")
        if decision.quantity is None or not decision.quantity > 0:
            raise ExecutionBlocked("the risk decision carries no positive quantity")
        if decision.decided_at_ms > now_ms:
            raise ExecutionBlocked("risk decision is from the future")
        result = (validator or SignalValidator()).check(signal, now_ms=now_ms, current_price=market_price,
                                                        expected_hash=decision.signal_hash)
        if not result.valid:
            raise ExecutionBlocked(f"signal failed validation at execution time: {list(result.failures)}")
        return cls(signal_id=signal.signal_id, signal_hash=signal.content_hash, symbol=signal.symbol,
                   side=signal.direction, quantity=float(decision.quantity), entry_reference=signal.entry_reference,
                   stop_loss=signal.stop_loss, take_profit=signal.take_profit, created_at_ms=int(now_ms),
                   risk_validator=decision.validator)
