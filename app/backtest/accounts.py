"""Simulated accounts. Spot and futures accounting are separate classes and are never mixed.

All money is ``Decimal`` in the quote currency (USDT). Fees are charged on the
fill notional of every fill. Slippage is not a separate charge: it is already
inside the fill price; ``slippage_cost`` only reports how much it cost
(``quantity x |fill - market price|``).

SpotAccount (default)
    cash             quote balance; a BUY pays notional + fee, a SELL receives notional - fee
    positions        longs only (no synthetic shorts)
    equity           cash + sum(quantity x mark)
    available        cash

FuturesAccount (simulation only; USDT-margined linear contracts, isolated margin)
    wallet           realized balance: fees, realized PnL and funding move it
    margin           notional at entry / leverage, reserved per position
    equity           wallet + unrealized PnL
    available        wallet - reserved margin + min(0, unrealized PnL)
    liquidation      long:  entry x (1 - 1/L) / (1 - mmr)     short: entry x (1 + 1/L) / (1 + mmr)
                     a liquidated position loses its whole isolated margin

``risk_view`` gives the Phase 8 risk engine its ``PortfolioState`` of the account.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from app.backtest.config import BacktestConfig
from app.risk.money import ONE, ZERO, D, RiskInputError, s
from app.risk.portfolio import PortfolioState, Position
from app.risk.sizing import BUY, SELL


@dataclass(frozen=True)
class FuturesPortfolioState(PortfolioState):
    """The futures account as the Phase 8 risk engine sees it.

    ``balance`` is the wallet. Futures positions tie up MARGIN, not their notional,
    so the available balance is ``wallet - margin used`` and the no-leverage rule
    "positions at cost <= balance" of ``PortfolioState.check`` is replaced by
    "margin used <= wallet". The risk engine's gross-exposure cap (<= 1 x equity)
    is unchanged, so leverage lowers the margin a position needs but never makes
    the position larger.
    """
    margin_used: object = ZERO

    def __post_init__(self) -> None:
        super().__post_init__()
        object.__setattr__(self, "margin_used", D(self.margin_used, "margin_used"))

    @property
    def available_balance(self) -> Decimal:
        return self.balance - self.margin_used

    def check(self, specs=None) -> list[tuple[str, str]]:
        issues = [i for i in super().check(specs) if not i[1].startswith("positions at cost")]
        if not issues and self.margin_used > self.balance:
            issues.append(("portfolio_inconsistent", f"margin used ({self.margin_used}) exceeds the wallet "
                                                     f"({self.balance})"))
        if not issues and self.equity <= 0:
            issues.append(("invalid_account_balance", f"equity must be > 0, got {self.equity}"))
        return issues


class AccountError(RuntimeError):
    """An account operation that would make the books inconsistent (a bug, never a market event)."""


def _sign(side: str) -> int:
    return 1 if side == BUY else -1


@dataclass
class SimPosition:
    position_id: str
    symbol: str
    side: str                       # BUY = long, SELL = short (futures only)
    quantity: Decimal               # open quantity
    initial_quantity: Decimal
    entry_price: Decimal            # fill price (slippage included)
    entry_market_price: Decimal     # market price the fill was derived from
    stop_loss: Decimal
    targets: list                   # [{"price": Decimal, "quantity": Decimal}] still open, nearest first
    opened_at_ms: int
    planned_risk: Decimal           # risk engine max expected loss for the filled quantity
    max_holding_bars: int | None = None
    bars_held: int = 0
    margin: Decimal = ZERO          # futures only
    liquidation_price: Decimal | None = None
    entry_fee: Decimal = ZERO
    entry_slippage_cost: Decimal = ZERO
    exit_fees: Decimal = ZERO
    exit_slippage_cost: Decimal = ZERO
    funding: Decimal = ZERO         # paid (+) / received (-)
    price_pnl: Decimal = ZERO       # realized quantity x price move (before fees)
    exits: list = field(default_factory=list)
    meta: dict = field(default_factory=dict)
    exit_pending: bool = False

    def unrealized(self, mark: Decimal) -> Decimal:
        return _sign(self.side) * self.quantity * (mark - self.entry_price)

    def to_state(self) -> dict:
        return {"position_id": self.position_id, "symbol": self.symbol, "side": self.side,
                "quantity": s(self.quantity), "initial_quantity": s(self.initial_quantity),
                "entry_price": s(self.entry_price), "entry_market_price": s(self.entry_market_price),
                "stop_loss": s(self.stop_loss),
                "targets": [{"price": s(t["price"]), "quantity": s(t["quantity"])} for t in self.targets],
                "opened_at_ms": self.opened_at_ms, "planned_risk": s(self.planned_risk),
                "max_holding_bars": self.max_holding_bars, "bars_held": self.bars_held, "margin": s(self.margin),
                "liquidation_price": s(self.liquidation_price), "entry_fee": s(self.entry_fee),
                "entry_slippage_cost": s(self.entry_slippage_cost), "exit_fees": s(self.exit_fees),
                "exit_slippage_cost": s(self.exit_slippage_cost), "funding": s(self.funding),
                "price_pnl": s(self.price_pnl), "exits": self.exits, "meta": self.meta,
                "exit_pending": self.exit_pending}

    @classmethod
    def from_state(cls, d: dict) -> SimPosition:
        dec = {k: D(d[k]) for k in ("quantity", "initial_quantity", "entry_price", "entry_market_price", "stop_loss",
                                    "planned_risk", "margin", "entry_fee", "entry_slippage_cost", "exit_fees",
                                    "exit_slippage_cost", "funding", "price_pnl")}
        return cls(position_id=d["position_id"], symbol=d["symbol"], side=d["side"], opened_at_ms=d["opened_at_ms"],
                   targets=[{"price": D(t["price"]), "quantity": D(t["quantity"])} for t in d["targets"]],
                   max_holding_bars=d.get("max_holding_bars"), bars_held=d.get("bars_held", 0),
                   liquidation_price=None if d.get("liquidation_price") is None else D(d["liquidation_price"]),
                   exits=list(d.get("exits") or []), meta=dict(d.get("meta") or {}),
                   exit_pending=bool(d.get("exit_pending")), **dec)


@dataclass(frozen=True)
class Fill:
    """One executed fill (entry or exit)."""
    side: str                    # BUY | SELL: the order side of this fill
    quantity: Decimal
    market_price: Decimal        # price before slippage (open, trigger level, close)
    price: Decimal               # fill price, slippage included
    fee: Decimal
    ts: int

    @property
    def notional(self) -> Decimal:
        return self.quantity * self.price

    @property
    def slippage_cost(self) -> Decimal:
        return self.quantity * abs(self.price - self.market_price)

    def to_dict(self) -> dict:
        return {"side": self.side, "quantity": s(self.quantity), "market_price": s(self.market_price),
                "price": s(self.price), "fee": s(self.fee), "notional": s(self.notional),
                "slippage_cost": s(self.slippage_cost), "fill_ts": self.ts}


class _Account:
    mode = "?"

    def __init__(self, config: BacktestConfig) -> None:
        self.config = config
        self.initial_balance = config.initial_balance
        self.positions: dict[str, SimPosition] = {}
        self.fees_paid = ZERO
        self.slippage_paid = ZERO
        self.funding_paid = ZERO
        self.realized_pnl = ZERO           # net: price PnL - fees - funding (closed parts)
        self.trades_closed = 0

    # ---------------------------------------------------------------- views
    def open_positions(self, symbol: str | None = None) -> list[SimPosition]:
        return [p for p in self.positions.values() if symbol is None or p.symbol == symbol]

    def exposure(self, marks: dict) -> Decimal:
        return sum((p.quantity * marks[p.symbol] for p in self.positions.values()), ZERO)

    def unrealized(self, marks: dict) -> Decimal:
        return sum((p.unrealized(marks[p.symbol]) for p in self.positions.values()), ZERO)

    def open_risk(self, marks: dict, fee_rate: Decimal, stop_slippage: Decimal) -> Decimal:
        """Net loss if every open position were stopped now (from the mark, exit costs included)."""
        out = ZERO
        for p in self.positions.values():
            x = p.stop_loss * (ONE - stop_slippage) if p.side == BUY else p.stop_loss * (ONE + stop_slippage)
            loss = _sign(p.side) * p.quantity * (marks[p.symbol] - x) + p.quantity * x * fee_rate
            out += max(ZERO, loss)
        return out

    def _risk_positions(self) -> tuple:
        return tuple(Position(p.position_id, p.symbol, p.side, p.quantity, p.entry_price, p.stop_loss,
                              p.opened_at_ms, p.targets[-1]["price"] if p.targets else None)
                     for p in self.positions.values())

    # --------------------------------------------------------------- fills
    def _fee(self, quantity: Decimal, price: Decimal) -> Decimal:
        return quantity * price * self.config.fee_rate

    def _record_exit(self, pos: SimPosition, fill: Fill, reason: str, extra: dict) -> dict:
        pnl = _sign(pos.side) * fill.quantity * (fill.price - pos.entry_price)
        pos.quantity -= fill.quantity
        pos.price_pnl += pnl
        pos.exit_fees += fill.fee
        pos.exit_slippage_cost += fill.slippage_cost
        self.fees_paid += fill.fee
        self.slippage_paid += fill.slippage_cost
        self.realized_pnl += pnl - fill.fee
        part = {"reason": reason, **fill.to_dict(), "price_pnl": s(pnl), **extra}
        pos.exits.append(part)
        return part

    def close_trade(self, pos: SimPosition, ts: int) -> dict:
        """Remove a fully closed position and return its trade record."""
        if pos.quantity != 0:
            raise AccountError(f"{pos.position_id}: {pos.quantity} still open")
        del self.positions[pos.position_id]
        self.trades_closed += 1
        # entry fee was charged to realized PnL at entry; the trade's net PnL includes every cost
        net = pos.price_pnl - pos.entry_fee - pos.exit_fees - pos.funding
        gross = pos.price_pnl + pos.entry_slippage_cost + pos.exit_slippage_cost
        exit_qty = sum((D(e["quantity"]) for e in pos.exits), ZERO)
        avg_exit = sum((D(e["quantity"]) * D(e["price"]) for e in pos.exits), ZERO) / exit_qty
        return {
            "position_id": pos.position_id, "symbol": pos.symbol, "side": pos.side, "mode": self.mode,
            "quantity": s(pos.initial_quantity), "entry_ts": pos.opened_at_ms, "exit_ts": ts,
            "entry_price": s(pos.entry_price), "entry_market_price": s(pos.entry_market_price),
            "avg_exit_price": s(avg_exit), "stop_loss": s(pos.stop_loss), "bars_held": pos.bars_held,
            "exit_reasons": [e["reason"] for e in pos.exits], "exits": pos.exits,
            "price_pnl": s(pos.price_pnl), "gross_pnl": s(gross),
            "fees": s(pos.entry_fee + pos.exit_fees), "slippage": s(pos.entry_slippage_cost + pos.exit_slippage_cost),
            "funding": s(pos.funding), "net_pnl": s(net), "planned_risk": s(pos.planned_risk),
            "r_multiple": s(net / pos.planned_risk) if pos.planned_risk > 0 else None,
            "entry_notional": s(pos.initial_quantity * pos.entry_price),
            "return_on_notional": s(net / (pos.initial_quantity * pos.entry_price)),
            "meta": pos.meta,
        }

    def _base_state(self) -> dict:
        return {"mode": self.mode, "fees_paid": s(self.fees_paid), "slippage_paid": s(self.slippage_paid),
                "funding_paid": s(self.funding_paid), "realized_pnl": s(self.realized_pnl),
                "trades_closed": self.trades_closed, "positions": [p.to_state() for p in self.positions.values()]}

    def _load_base(self, d: dict) -> None:
        if d.get("mode") != self.mode:
            raise AccountError(f"state is for a {d.get('mode')} account, not {self.mode}")
        self.fees_paid, self.slippage_paid = D(d["fees_paid"]), D(d["slippage_paid"])
        self.funding_paid, self.realized_pnl = D(d["funding_paid"]), D(d["realized_pnl"])
        self.trades_closed = int(d["trades_closed"])
        self.positions = {p["position_id"]: SimPosition.from_state(p) for p in d["positions"]}


class SpotAccount(_Account):
    """Long-only spot account. A SELL can only reduce or close an existing long."""
    mode = "spot"

    def __init__(self, config: BacktestConfig) -> None:
        if config.is_futures:
            raise AccountError("SpotAccount needs a spot-mode config")
        super().__init__(config)
        self.cash = config.initial_balance

    def equity(self, marks: dict) -> Decimal:
        return self.cash + sum((p.quantity * marks[p.symbol] for p in self.positions.values()), ZERO)

    def available(self, marks: dict | None = None) -> Decimal:
        return self.cash

    def can_open(self, side: str, quantity: Decimal, price: Decimal) -> tuple[bool, str]:
        if side != BUY:
            return False, "spot mode has no short positions"
        need = quantity * price + self._fee(quantity, price)
        if need > self.cash:
            return False, f"needs {need:.4f} (notional + fee), cash {self.cash:.4f}"
        return True, ""

    def open(self, pos: SimPosition, fill: Fill) -> None:
        ok, why = self.can_open(pos.side, fill.quantity, fill.price)
        if not ok:
            raise AccountError(why)
        self.cash -= fill.notional + fill.fee
        pos.entry_fee, pos.entry_slippage_cost = fill.fee, fill.slippage_cost
        self.fees_paid += fill.fee
        self.slippage_paid += fill.slippage_cost
        self.realized_pnl -= fill.fee
        self.positions[pos.position_id] = pos

    def reduce(self, pos: SimPosition, fill: Fill, reason: str, **extra) -> dict:
        if fill.side != SELL or fill.quantity > pos.quantity:
            raise AccountError(f"spot exit must SELL at most the open quantity ({fill.quantity} > {pos.quantity})")
        self.cash += fill.notional - fill.fee
        return self._record_exit(pos, fill, reason, extra)

    def risk_view(self, marks: dict, as_of_ms: int) -> PortfolioState:
        at_cost = sum((p.quantity * p.entry_price for p in self.positions.values()), ZERO)
        return PortfolioState(balance=self.cash + at_cost, positions=self._risk_positions(), marks=dict(marks),
                              as_of_ms=as_of_ms)

    def to_state(self) -> dict:
        return {**self._base_state(), "cash": s(self.cash)}

    def load_state(self, d: dict) -> None:
        self._load_base(d)
        self.cash = D(d["cash"])


class FuturesAccount(_Account):
    """Simulated USDT-margined perpetual account, isolated margin, long and short."""
    mode = "futures"

    def __init__(self, config: BacktestConfig) -> None:
        if not config.is_futures:
            raise AccountError("FuturesAccount needs a futures-mode config")
        super().__init__(config)
        self.wallet = config.initial_balance

    @property
    def margin_used(self) -> Decimal:
        return sum((p.margin for p in self.positions.values()), ZERO)

    def equity(self, marks: dict) -> Decimal:
        return self.wallet + self.unrealized(marks)

    def available(self, marks: dict | None = None) -> Decimal:
        u = self.unrealized(marks) if marks else ZERO
        return self.wallet - self.margin_used + min(ZERO, u)

    def liquidation_price(self, side: str, entry: Decimal) -> Decimal:
        lev, mmr = self.config.leverage, self.config.maintenance_margin_rate
        return entry * (ONE - ONE / lev) / (ONE - mmr) if side == BUY else entry * (ONE + ONE / lev) / (ONE + mmr)

    def can_open(self, side: str, quantity: Decimal, price: Decimal, marks: dict | None = None) -> tuple[bool, str]:
        need = quantity * price / self.config.leverage + self._fee(quantity, price)
        free = self.available(marks)
        if need > free:
            return False, f"needs {need:.4f} (margin + fee), available {free:.4f}"
        return True, ""

    def open(self, pos: SimPosition, fill: Fill, marks: dict | None = None) -> None:
        ok, why = self.can_open(pos.side, fill.quantity, fill.price, marks)
        if not ok:
            raise AccountError(why)
        pos.margin = fill.notional / self.config.leverage
        pos.liquidation_price = self.liquidation_price(pos.side, fill.price)
        self.wallet -= fill.fee
        pos.entry_fee, pos.entry_slippage_cost = fill.fee, fill.slippage_cost
        self.fees_paid += fill.fee
        self.slippage_paid += fill.slippage_cost
        self.realized_pnl -= fill.fee
        self.positions[pos.position_id] = pos

    def reduce(self, pos: SimPosition, fill: Fill, reason: str, **extra) -> dict:
        if fill.side == pos.side or fill.quantity > pos.quantity:
            raise AccountError("futures exit must be on the opposite side and at most the open quantity")
        released = pos.margin * fill.quantity / pos.quantity
        part = self._record_exit(pos, fill, reason, extra)
        self.wallet += D(part["price_pnl"]) - fill.fee
        pos.margin -= released
        return part

    def liquidate(self, pos: SimPosition, market_price: Decimal, ts: int) -> dict:
        """Close at the liquidation; the loss is the whole isolated margin (conservative)."""
        loss = pos.margin
        qty = pos.quantity
        # effective price at which the margin is exactly lost
        price = pos.entry_price - loss / qty if pos.side == BUY else pos.entry_price + loss / qty
        fill = Fill(SELL if pos.side == BUY else BUY, qty, market_price, price, ZERO, ts)
        pnl = _sign(pos.side) * qty * (price - pos.entry_price)          # = -margin
        pos.quantity = ZERO
        pos.price_pnl += pnl
        self.realized_pnl += pnl
        self.wallet += pnl
        pos.margin = ZERO
        part = {"reason": "liquidation", **fill.to_dict(), "price_pnl": s(pnl),
                "liquidation_price": s(pos.liquidation_price)}
        pos.exits.append(part)
        return part

    def pay_funding(self, pos: SimPosition, mark: Decimal) -> Decimal:
        rate = self.config.funding_rate_8h
        amount = pos.quantity * mark * rate
        if self.config.funding_mode == "longs_pay" and pos.side == SELL:
            amount = -amount
        self.wallet -= amount
        pos.funding += amount
        self.funding_paid += amount
        self.realized_pnl -= amount
        return amount

    def risk_view(self, marks: dict, as_of_ms: int) -> FuturesPortfolioState:
        return FuturesPortfolioState(balance=self.wallet, positions=self._risk_positions(), marks=dict(marks),
                                     as_of_ms=as_of_ms, margin_used=self.margin_used)

    def to_state(self) -> dict:
        return {**self._base_state(), "wallet": s(self.wallet)}

    def load_state(self, d: dict) -> None:
        self._load_base(d)
        self.wallet = D(d["wallet"])


def make_account(config: BacktestConfig):
    return FuturesAccount(config) if config.is_futures else SpotAccount(config)


def check_books(account, marks: dict) -> list[str]:
    """Invariants that must always hold (tested; the paper trader checks them after every candle)."""
    issues = []
    for p in account.positions.values():
        if p.quantity <= 0:
            issues.append(f"{p.position_id}: non-positive open quantity {p.quantity}")
        if account.mode == "spot" and p.side != BUY:
            issues.append(f"{p.position_id}: short position in a spot account")
        if sum((t["quantity"] for t in p.targets), ZERO) > p.quantity:
            issues.append(f"{p.position_id}: target quantities exceed the open quantity")
    if account.mode == "spot" and account.cash < 0:
        issues.append(f"negative cash {account.cash}")
    try:
        if account.equity(marks) <= 0:
            issues.append("equity <= 0")
    except (KeyError, RiskInputError) as exc:
        issues.append(f"cannot value the account: {exc}")
    return issues


__all__ = ["AccountError", "Fill", "FuturesAccount", "FuturesPortfolioState", "SimPosition", "SpotAccount", "check_books", "make_account"]
