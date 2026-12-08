"""Portfolio state as the risk engine sees it (paper account, quote currency).

    balance            realized equity: cash + open positions at cost (changes only when trades close)
    unrealized PnL     BUY: qty x (mark - entry); SELL: qty x (entry - mark)
    equity             balance + unrealized PnL
    used notional      sum of qty x entry (cash or margin tied up; no leverage)
    available balance  balance - used notional
    open risk          per position: max(0, net loss if stopped, measured from ENTRY) -- the planned heat
    risk from mark     per position: max(0, net loss if stopped, measured from the current MARK)

``check()`` reports inconsistent states. The risk engine treats any of them as
a reason to halt trading (fail closed).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from app.risk.config import Costs, InstrumentSpec
from app.risk.money import ZERO, D, RiskInputError, s
from app.risk.sizing import BUY, SELL, SIDES, stop_fill


@dataclass(frozen=True)
class Position:
    position_id: str
    symbol: str
    side: str
    quantity: object
    entry_price: object
    stop_loss: object
    opened_at_ms: int
    take_profit: object = None

    def __post_init__(self) -> None:
        for name in ("quantity", "entry_price", "stop_loss"):
            object.__setattr__(self, name, D(getattr(self, name), f"position {self.position_id} {name}"))
        if self.take_profit is not None:
            object.__setattr__(self, "take_profit", D(self.take_profit, "take_profit"))

    def unrealized_pnl(self, mark: Decimal) -> Decimal:
        return self.quantity * (mark - self.entry_price) if self.side == BUY else \
            self.quantity * (self.entry_price - mark)

    def notional(self, price: Decimal) -> Decimal:
        return self.quantity * price

    def open_risk(self, costs: Costs) -> Decimal:
        """Net loss if stopped, from the entry price (exit costs included, entry costs already paid)."""
        return max(ZERO, self._loss_from(self.entry_price, costs))

    def risk_from_mark(self, mark: Decimal, costs: Costs) -> Decimal:
        return max(ZERO, self._loss_from(mark, costs))

    def _loss_from(self, ref: Decimal, costs: Costs) -> Decimal:
        x = stop_fill(self.side, self.stop_loss, costs)
        f = costs.fee_rate
        if self.side == BUY:
            return self.quantity * (ref - x) + self.quantity * x * f
        return self.quantity * (x - ref) + self.quantity * x * f

    def to_dict(self, mark: Decimal | None = None) -> dict:
        d = {"position_id": self.position_id, "symbol": self.symbol, "side": self.side,
             "quantity": s(self.quantity), "entry_price": s(self.entry_price), "stop_loss": s(self.stop_loss),
             "take_profit": s(self.take_profit), "opened_at_ms": self.opened_at_ms}
        if mark is not None:
            d.update(mark=s(mark), unrealized_pnl=s(self.unrealized_pnl(mark)))
        return d


@dataclass(frozen=True)
class PortfolioState:
    balance: object
    positions: tuple = ()
    marks: dict = field(default_factory=dict)       # symbol -> mark price
    as_of_ms: int | None = None
    currency: str = "USDT"

    def __post_init__(self) -> None:
        object.__setattr__(self, "balance", D(self.balance, "balance"))
        object.__setattr__(self, "positions", tuple(self.positions))
        object.__setattr__(self, "marks", {k: D(v, f"mark {k}") for k, v in dict(self.marks).items()})

    # ------------------------------------------------------------ valuation
    def mark(self, symbol: str) -> Decimal:
        if symbol not in self.marks:
            raise RiskInputError("portfolio_inconsistent", f"no mark price for open position in {symbol}")
        return self.marks[symbol]

    @property
    def unrealized_pnl(self) -> Decimal:
        return sum((p.unrealized_pnl(self.mark(p.symbol)) for p in self.positions), ZERO)

    @property
    def equity(self) -> Decimal:
        return self.balance + self.unrealized_pnl

    @property
    def used_notional(self) -> Decimal:
        return sum((p.notional(p.entry_price) for p in self.positions), ZERO)

    @property
    def available_balance(self) -> Decimal:
        return self.balance - self.used_notional

    def exposure(self, symbol: str | None = None) -> Decimal:
        """Gross notional at mark (all symbols, or one)."""
        return sum((p.notional(self.mark(p.symbol)) for p in self.positions
                    if symbol is None or p.symbol == symbol), ZERO)

    def net_exposure(self, symbol: str | None = None) -> Decimal:
        return sum(((1 if p.side == BUY else -1) * p.notional(self.mark(p.symbol)) for p in self.positions
                    if symbol is None or p.symbol == symbol), ZERO)

    def open_risk(self, costs: Costs) -> Decimal:
        return sum((p.open_risk(costs) for p in self.positions), ZERO)

    def risk_from_marks(self, costs: Costs) -> Decimal:
        return sum((p.risk_from_mark(self.mark(p.symbol), costs) for p in self.positions), ZERO)

    def positions_in(self, symbol: str) -> list[Position]:
        return [p for p in self.positions if p.symbol == symbol]

    # ---------------------------------------------------------- consistency
    def check(self, specs: dict[str, InstrumentSpec] | None = None) -> list[tuple[str, str]]:
        """Problems that make the state unusable, as (reason code, detail)."""
        issues = []
        if self.balance <= 0:
            issues.append(("invalid_account_balance", f"balance must be > 0, got {self.balance}"))
        ids = [p.position_id for p in self.positions]
        if len(ids) != len(set(ids)):
            issues.append(("portfolio_inconsistent", "duplicate position ids"))
        for p in self.positions:
            where = f"position {p.position_id}"
            if p.side not in SIDES:
                issues.append(("portfolio_inconsistent", f"{where}: side {p.side!r}"))
                continue
            if p.quantity <= 0 or p.entry_price <= 0 or p.stop_loss <= 0:
                issues.append(("portfolio_inconsistent", f"{where}: quantity, entry and stop must be > 0"))
            if specs is not None and p.symbol not in specs:
                issues.append(("portfolio_inconsistent", f"{where}: unknown symbol {p.symbol}"))
            m = self.marks.get(p.symbol)
            if m is None or m <= 0:
                issues.append(("portfolio_inconsistent", f"{where}: no valid mark price for {p.symbol}"))
            elif (p.side == BUY and p.stop_loss >= m) or (p.side == SELL and p.stop_loss <= m):
                issues.append(("portfolio_inconsistent",
                               f"{where}: price {m} is beyond its stop {p.stop_loss} but the position is open"))
        if not issues and self.available_balance < 0:
            issues.append(("portfolio_inconsistent",
                           f"positions at cost ({self.used_notional}) exceed the balance ({self.balance})"))
        if not issues and self.equity <= 0:
            issues.append(("invalid_account_balance", f"equity must be > 0, got {self.equity}"))
        return issues

    def to_dict(self, costs: Costs | None = None) -> dict:
        d = {"balance": s(self.balance), "currency": self.currency, "as_of_ms": self.as_of_ms,
             "positions": [p.to_dict(self.marks.get(p.symbol)) for p in self.positions]}
        try:
            d.update(equity=s(self.equity), available_balance=s(self.available_balance),
                     gross_exposure=s(self.exposure()), net_exposure=s(self.net_exposure()))
            if costs is not None:
                d.update(open_risk=s(self.open_risk(costs)))
        except RiskInputError as exc:
            d["error"] = exc.code
        return d


__all__ = ["Position", "PortfolioState"]
