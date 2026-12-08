"""Read queries behind the API. Only fixed, parameterised SELECTs with whitelisted filters: no client-supplied
SQL, column names or sort expressions reach the database."""

from __future__ import annotations

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from app.api.dependencies import Page, TimeRange
from app.api.errors import ApiError
from app.db.models import (BacktestRun, MarketCandle, PaperAccount, PaperFill, PaperOrder, PaperState,
                           PortfolioSnapshot, TradingSignal)


def _page(s: Session, stmt: Select, page: Page, *order) -> tuple[list, int]:
    total = s.scalar(select(func.count()).select_from(stmt.order_by(None).subquery()))
    rows = s.execute(stmt.order_by(*order).limit(page.limit).offset(page.offset)).all()
    return rows, total


def _range(stmt: Select, column, rng: TimeRange) -> Select:
    if rng.start is not None:
        stmt = stmt.where(column >= rng.start)
    if rng.end is not None:
        stmt = stmt.where(column < rng.end)
    return stmt


# ------------------------------------------------------------------ market data
def series(s: Session) -> list[dict]:
    rows = s.execute(select(MarketCandle.symbol, MarketCandle.timeframe, func.count(),
                            func.min(MarketCandle.open_time), func.max(MarketCandle.open_time))
                     .group_by(MarketCandle.symbol, MarketCandle.timeframe)
                     .order_by(MarketCandle.symbol, MarketCandle.timeframe)).all()
    return [{"symbol": r[0], "timeframe": r[1], "candles": r[2], "first_open_time": r[3], "last_open_time": r[4]}
            for r in rows]


def resolve_symbol(s: Session, raw: str) -> str:
    """'SOLUSDT', 'SOL-USDT', 'SOL_USDT' -> the stored 'SOL/USDT' (404 when unknown)."""
    key = raw.replace("-", "").replace("_", "").replace("/", "").upper()
    for (symbol,) in s.execute(select(MarketCandle.symbol).distinct()):
        if symbol.replace("/", "").upper() == key:
            return symbol
    raise ApiError(404, "not_found", f"no market data for symbol {raw!r}")


def candles(s: Session, symbol: str, timeframe: str, rng: TimeRange, page: Page, descending: bool):
    stmt = _range(select(MarketCandle).where(MarketCandle.symbol == symbol, MarketCandle.timeframe == timeframe),
                  MarketCandle.open_time, rng)
    order = MarketCandle.open_time.desc() if descending else MarketCandle.open_time.asc()
    rows, total = _page(s, stmt, page, order)
    return [r[0] for r in rows], total


# --------------------------------------------------------------------- signals
def signals(s: Session, *, symbol, timeframe, direction, status, strategy, rng: TimeRange, page: Page):
    stmt = select(TradingSignal)
    for col, value in ((TradingSignal.symbol, symbol), (TradingSignal.timeframe, timeframe),
                       (TradingSignal.direction, direction), (TradingSignal.status, status),
                       (TradingSignal.strategy, strategy)):
        if value is not None:
            stmt = stmt.where(col == value)
    stmt = _range(stmt, TradingSignal.signal_time, rng)
    rows, total = _page(s, stmt, page, TradingSignal.signal_time.desc(), TradingSignal.id.desc())
    return [r[0] for r in rows], total


def signal(s: Session, signal_id: str) -> TradingSignal:
    row = s.scalar(select(TradingSignal).where(TradingSignal.signal_id == signal_id))
    if row is None:
        raise ApiError(404, "not_found", "signal not found")
    return row


# ------------------------------------------------------------------- portfolio
def account(s: Session, name: str) -> PaperAccount:
    acc = s.scalar(select(PaperAccount).where(PaperAccount.name == name))
    if acc is None:
        raise ApiError(404, "not_found", f"paper account {name!r} not found")
    return acc


def portfolio(s: Session, name: str | None) -> list[dict]:
    accounts = [account(s, name)] if name else list(s.scalars(select(PaperAccount).order_by(PaperAccount.name)))
    out = []
    for acc in accounts:
        st = s.get(PaperState, acc.id)
        snap = s.scalar(select(PortfolioSnapshot).where(PortfolioSnapshot.account_id == acc.id)
                        .order_by(PortfolioSnapshot.timestamp.desc()).limit(1))
        out.append({"account": acc, "last_processed_close": st.last_close_time if st else None,
                    "kill_switch": ((st.state or {}).get("kill_switch") or {}).get("state") if st else None,
                    "latest_snapshot": snap, "health": st.health if st else None})
    return out


def history(s: Session, name: str, rng: TimeRange, page: Page):
    acc = account(s, name)
    stmt = _range(select(PortfolioSnapshot).where(PortfolioSnapshot.account_id == acc.id),
                  PortfolioSnapshot.timestamp, rng)
    rows, total = _page(s, stmt, page, PortfolioSnapshot.timestamp.desc())
    return [r[0] for r in rows], total


# ------------------------------------------------------------------- backtests
def backtests(s: Session, *, strategy, mode, period, variant, status, protocol_hash, page: Page):
    stmt = select(BacktestRun)
    for col, value in ((BacktestRun.strategy, strategy), (BacktestRun.mode, mode), (BacktestRun.period, period),
                       (BacktestRun.variant, variant), (BacktestRun.status, status),
                       (BacktestRun.protocol_hash, protocol_hash)):
        if value is not None:
            stmt = stmt.where(col == value)
    rows, total = _page(s, stmt, page, BacktestRun.created_at.desc(), BacktestRun.id.desc())
    return [r[0] for r in rows], total


def backtest(s: Session, run_id: str) -> BacktestRun:
    row = s.scalar(select(BacktestRun).where(BacktestRun.run_id == run_id))
    if row is None:
        raise ApiError(404, "not_found", "backtest run not found")
    return row


# ----------------------------------------------------------------------- paper
def orders(s: Session, *, account_name, status, kind, signal_id, rng: TimeRange, page: Page):
    stmt = select(PaperOrder, PaperAccount.name).join(PaperAccount, PaperAccount.id == PaperOrder.account_id)
    if account_name is not None:
        stmt = stmt.where(PaperAccount.id == account(s, account_name).id)
    for col, value in ((PaperOrder.status, status), (PaperOrder.kind, kind), (PaperOrder.signal_id, signal_id)):
        if value is not None:
            stmt = stmt.where(col == value)
    stmt = _range(stmt, PaperOrder.submitted_time, rng)
    rows, total = _page(s, stmt, page, PaperOrder.submitted_time.desc(), PaperOrder.id.desc())
    return [_with_account(o, n) for o, n in rows], total


def fills(s: Session, *, account_name, order_id, position_id, reason, rng: TimeRange, page: Page):
    stmt = select(PaperFill, PaperAccount.name).join(PaperAccount, PaperAccount.id == PaperFill.account_id)
    if account_name is not None:
        stmt = stmt.where(PaperAccount.id == account(s, account_name).id)
    for col, value in ((PaperFill.order_id, order_id), (PaperFill.position_id, position_id),
                       (PaperFill.reason, reason)):
        if value is not None:
            stmt = stmt.where(col == value)
    stmt = _range(stmt, PaperFill.filled_at, rng)
    rows, total = _page(s, stmt, page, PaperFill.filled_at.desc(), PaperFill.id.desc())
    return [_with_account(f, n) for f, n in rows], total


def _with_account(obj, name: str) -> dict:
    data = {c.key: getattr(obj, c.key) for c in obj.__mapper__.column_attrs}
    return {**data, "account": name}


__all__ = ["backtest", "backtests", "candles", "fills", "history", "orders", "portfolio", "resolve_symbol",
           "series", "signal", "signals"]
