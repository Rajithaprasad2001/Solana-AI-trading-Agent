"""SQLAlchemy 2.x declarative models: the PostgreSQL schema (migration 0001 creates exactly this; tested).

Conventions
- Money, prices, quantities: unconstrained ``NUMERIC`` -> Python ``Decimal``. PostgreSQL stores the exact
  value given (no rounding to a fixed scale, no float anywhere).
- Time: ``TIMESTAMPTZ`` in UTC. Phase 9 uses integer epoch milliseconds; ``app.db.timeutil`` converts exactly.
- Natural keys of the simulation are kept and made UNIQUE; a duplicate is refused, never overwritten.
  ``order_id`` and ``position_id`` are deterministic per paper account (``ord:<signal_id>``), so they are
  unique per (account, id). ``signal_id`` is unique globally (it does not depend on the account).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index,
                        Integer, MetaData, Numeric, String, Text, UniqueConstraint, func, text)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

Money = Numeric(asdecimal=True)
TS = DateTime(timezone=True)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


def _created():
    return mapped_column(TS, nullable=False, server_default=func.now())


# ===================================================================== market data
class MarketCandle(Base):
    __tablename__ = "market_candles"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(8), nullable=False)
    open_time: Mapped[datetime] = mapped_column(TS, nullable=False)
    close_time: Mapped[datetime] = mapped_column(TS, nullable=False)
    open: Mapped[Decimal] = mapped_column(Money, nullable=False)
    high: Mapped[Decimal] = mapped_column(Money, nullable=False)
    low: Mapped[Decimal] = mapped_column(Money, nullable=False)
    close: Mapped[Decimal] = mapped_column(Money, nullable=False)
    volume: Mapped[Decimal] = mapped_column(Money, nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False, server_default="binance")
    created_at: Mapped[datetime] = _created()

    __table_args__ = (
        UniqueConstraint("symbol", "timeframe", "open_time"),
        CheckConstraint("close_time > open_time", name="time_order"),
        CheckConstraint("low > 0 AND high >= low AND high >= open AND high >= close AND low <= open "
                        "AND low <= close", name="ohlc_valid"),
        CheckConstraint("volume >= 0", name="volume_nonnegative"),
    )


# ======================================================================= signals
class TradingSignal(Base):
    """One signal-engine output (account-independent). Full original signal in ``evidence``."""
    __tablename__ = "trading_signals"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    signal_id: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    content_hash: Mapped[str | None] = mapped_column(String(64))
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(8), nullable=False)
    direction: Mapped[str] = mapped_column(String(8), nullable=False)
    signal_time: Mapped[datetime] = mapped_column(TS, nullable=False)
    valid_until: Mapped[datetime | None] = mapped_column(TS)
    confidence: Mapped[str | None] = mapped_column(String(16))
    entry_price: Mapped[Decimal | None] = mapped_column(Money)
    stop_loss: Mapped[Decimal | None] = mapped_column(Money)
    take_profit: Mapped[Decimal | None] = mapped_column(Money)
    risk_reward: Mapped[Decimal | None] = mapped_column(Money)
    risk_reward_net: Mapped[Decimal | None] = mapped_column(Money)
    strategy: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    engine_version: Mapped[str | None] = mapped_column(String(64))
    config_id: Mapped[str | None] = mapped_column(String(64))
    feature_schema_id: Mapped[str | None] = mapped_column(String(128))
    model_id: Mapped[str | None] = mapped_column(String(128))
    evidence: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = _created()

    __table_args__ = (
        CheckConstraint("direction IN ('BUY', 'SELL', 'HOLD')", name="direction_valid"),
        CheckConstraint("status IN ('actionable', 'hold')", name="status_valid"),
        Index(None, "symbol", "timeframe", "signal_time"),
        Index(None, "strategy", "signal_time"),
    )


# ================================================================ paper accounts
class PaperAccount(Base):
    __tablename__ = "paper_accounts"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    mode: Mapped[str] = mapped_column(String(8), nullable=False)
    strategy: Mapped[str] = mapped_column(String(64), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(8), nullable=False)
    initial_balance: Mapped[Decimal] = mapped_column(Money, nullable=False)
    backtest_config_id: Mapped[str] = mapped_column(String(32), nullable=False)
    risk_config_id: Mapped[str] = mapped_column(String(32), nullable=False)
    real_orders: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    meta: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = _created()

    __table_args__ = (
        CheckConstraint("mode IN ('spot', 'futures')", name="mode_valid"),
        CheckConstraint("real_orders = false", name="paper_only"),
        CheckConstraint("name ~ '^[A-Za-z0-9_.-]+$'", name="name_valid"),
        CheckConstraint("initial_balance > 0", name="balance_positive"),
    )


class PaperState(Base):
    """Restart point: the full simulation state after the last committed candle (one row per account)."""
    __tablename__ = "paper_state"
    account_id: Mapped[int] = mapped_column(ForeignKey("paper_accounts.id", ondelete="RESTRICT"), primary_key=True)
    last_close_time: Mapped[datetime | None] = mapped_column(TS)
    state: Mapped[dict] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TS, nullable=False, server_default=func.now())
    health: Mapped[dict | None] = mapped_column(JSONB)
    health_updated_at: Mapped[datetime | None] = mapped_column(TS)


class PaperEvent(Base):
    """The Phase 9 event log, 1:1 (``seq`` is the simulation's deterministic sequence number)."""
    __tablename__ = "paper_events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("paper_accounts.id", ondelete="RESTRICT"), nullable=False)
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    event_time: Mapped[datetime] = mapped_column(TS, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    data: Mapped[dict] = mapped_column(JSONB, nullable=False)
    recorded_at: Mapped[datetime] = _created()

    __table_args__ = (
        UniqueConstraint("account_id", "seq"),
        CheckConstraint("seq >= 0", name="seq_nonnegative"),
        Index(None, "account_id", "kind", "event_time"),
    )


class PaperDecision(Base):
    """The signal decision at each processed candle close (monitoring: 'current signal')."""
    __tablename__ = "paper_decisions"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("paper_accounts.id", ondelete="RESTRICT"), nullable=False)
    close_time: Mapped[datetime] = mapped_column(TS, nullable=False)
    status: Mapped[str | None] = mapped_column(String(16))
    direction: Mapped[str | None] = mapped_column(String(8))
    signal_id: Mapped[str | None] = mapped_column(ForeignKey("trading_signals.signal_id", ondelete="RESTRICT"))
    outcome: Mapped[str | None] = mapped_column(String(32))
    data: Mapped[dict] = mapped_column(JSONB, nullable=False)

    __table_args__ = (UniqueConstraint("account_id", "close_time"), Index(None, "signal_id"))


class PaperOrder(Base):
    """A SIMULATED order (never sent to an exchange)."""
    __tablename__ = "paper_orders"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("paper_accounts.id", ondelete="RESTRICT"), nullable=False)
    order_id: Mapped[str] = mapped_column(String(240), nullable=False)
    signal_id: Mapped[str | None] = mapped_column(ForeignKey("trading_signals.signal_id", ondelete="RESTRICT"))
    position_id: Mapped[str | None] = mapped_column(String(240))
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    side: Mapped[str] = mapped_column(String(4), nullable=False)
    order_type: Mapped[str] = mapped_column(String(8), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Money, nullable=False)
    price: Mapped[Decimal | None] = mapped_column(Money)
    stop_loss: Mapped[Decimal | None] = mapped_column(Money)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    status_code: Mapped[str | None] = mapped_column(String(64))
    submitted_time: Mapped[datetime] = mapped_column(TS, nullable=False)
    data: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(TS, nullable=False, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("account_id", "order_id"),
        CheckConstraint("kind IN ('entry', 'exit')", name="kind_valid"),
        CheckConstraint("side IN ('BUY', 'SELL')", name="side_valid"),
        CheckConstraint("order_type IN ('market', 'limit')", name="type_valid"),
        CheckConstraint("status IN ('submitted', 'filled', 'partially_filled', 'rejected', 'cancelled')",
                        name="status_valid"),
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint("kind = 'exit' OR signal_id IS NOT NULL", name="entry_has_signal"),
        Index(None, "account_id", "status", "submitted_time"),
    )


class PaperFill(Base):
    """A SIMULATED fill. Entry and market-exit fills belong to an order; stop-loss, take-profit and
    liquidation fills are triggered by a position's levels and have no order (Phase 9 model)."""
    __tablename__ = "paper_fills"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("paper_accounts.id", ondelete="RESTRICT"), nullable=False)
    fill_id: Mapped[str] = mapped_column(String(120), nullable=False)
    event_seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    order_id: Mapped[str | None] = mapped_column(String(240))
    position_id: Mapped[str] = mapped_column(String(240), nullable=False)
    reason: Mapped[str] = mapped_column(String(32), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    side: Mapped[str] = mapped_column(String(4), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Money, nullable=False)
    market_price: Mapped[Decimal] = mapped_column(Money, nullable=False)
    fill_price: Mapped[Decimal] = mapped_column(Money, nullable=False)
    fee: Mapped[Decimal] = mapped_column(Money, nullable=False)
    slippage: Mapped[Decimal] = mapped_column(Money, nullable=False)
    intrabar: Mapped[bool] = mapped_column(Boolean, nullable=False)
    filled_at: Mapped[datetime] = mapped_column(TS, nullable=False)

    __table_args__ = (
        UniqueConstraint("account_id", "fill_id"),
        UniqueConstraint("account_id", "event_seq"),
        ForeignKeyConstraint(["account_id", "order_id"], ["paper_orders.account_id", "paper_orders.order_id"],
                             name="fk_paper_fills_order", ondelete="RESTRICT"),
        ForeignKeyConstraint(["account_id", "event_seq"], ["paper_events.account_id", "paper_events.seq"],
                             name="fk_paper_fills_event", ondelete="RESTRICT"),
        CheckConstraint("side IN ('BUY', 'SELL')", name="side_valid"),
        CheckConstraint("quantity > 0 AND fill_price > 0 AND fee >= 0 AND slippage >= 0", name="amounts_valid"),
        CheckConstraint("order_id IS NOT NULL OR reason IN ('stop_loss', 'take_profit', 'liquidation')",
                        name="order_or_level"),
        Index(None, "account_id", "filled_at"),
        Index(None, "account_id", "position_id"),
    )


class PaperTrade(Base):
    """A closed position with its full provenance (``data`` = the Phase 9 trade record)."""
    __tablename__ = "paper_trades"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("paper_accounts.id", ondelete="RESTRICT"), nullable=False)
    position_id: Mapped[str] = mapped_column(String(240), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    side: Mapped[str] = mapped_column(String(4), nullable=False)
    entry_time: Mapped[datetime] = mapped_column(TS, nullable=False)
    exit_time: Mapped[datetime] = mapped_column(TS, nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Money, nullable=False)
    entry_price: Mapped[Decimal] = mapped_column(Money, nullable=False)
    avg_exit_price: Mapped[Decimal] = mapped_column(Money, nullable=False)
    fees: Mapped[Decimal] = mapped_column(Money, nullable=False)
    slippage: Mapped[Decimal] = mapped_column(Money, nullable=False)
    funding: Mapped[Decimal] = mapped_column(Money, nullable=False)
    net_pnl: Mapped[Decimal] = mapped_column(Money, nullable=False)
    r_multiple: Mapped[Decimal | None] = mapped_column(Money)
    signal_id: Mapped[str | None] = mapped_column(String(200))
    data: Mapped[dict] = mapped_column(JSONB, nullable=False)

    __table_args__ = (
        UniqueConstraint("account_id", "position_id"),
        CheckConstraint("exit_time >= entry_time", name="time_order"),
        Index(None, "account_id", "exit_time"),
    )


class PortfolioSnapshot(Base):
    __tablename__ = "portfolio_snapshots"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("paper_accounts.id", ondelete="RESTRICT"), nullable=False)
    timestamp: Mapped[datetime] = mapped_column(TS, nullable=False)
    cash: Mapped[Decimal] = mapped_column(Money, nullable=False)
    equity: Mapped[Decimal] = mapped_column(Money, nullable=False)
    realized_pnl: Mapped[Decimal] = mapped_column(Money, nullable=False)
    unrealized_pnl: Mapped[Decimal] = mapped_column(Money, nullable=False)
    exposure: Mapped[Decimal] = mapped_column(Money, nullable=False)
    drawdown: Mapped[Decimal] = mapped_column(Money, nullable=False)
    open_position_count: Mapped[int] = mapped_column(Integer, nullable=False)
    open_positions: Mapped[list] = mapped_column(JSONB, nullable=False)

    __table_args__ = (
        UniqueConstraint("account_id", "timestamp"),
        CheckConstraint("drawdown >= 0 AND open_position_count >= 0", name="values_valid"),
    )


# ===================================================================== backtests
class BacktestRun(Base):
    """One backtest execution. ``run_id`` is unique per execution (a UUID); identical configurations can be run
    any number of times. ``result_fingerprint`` / ``protocol_hash`` / ``dataset_fingerprint`` are NOT unique."""
    __tablename__ = "backtest_runs"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    import_key: Mapped[str | None] = mapped_column(String(128), unique=True)
    strategy: Mapped[str] = mapped_column(String(64), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(8), nullable=False)
    mode: Mapped[str] = mapped_column(String(8), nullable=False)
    period: Mapped[str | None] = mapped_column(String(32))
    variant: Mapped[str | None] = mapped_column(String(32))
    protocol_version: Mapped[str | None] = mapped_column(String(64))
    protocol_hash: Mapped[str | None] = mapped_column(String(64))
    dataset_id: Mapped[str | None] = mapped_column(String(128))
    dataset_fingerprint: Mapped[str | None] = mapped_column(String(64))
    result_fingerprint: Mapped[str | None] = mapped_column(String(64))
    experiment_id: Mapped[str | None] = mapped_column(String(64))
    backtest_config_id: Mapped[str | None] = mapped_column(String(32))
    risk_config_id: Mapped[str | None] = mapped_column(String(32))
    code_commit: Mapped[str | None] = mapped_column(String(64))
    start_time: Mapped[datetime] = mapped_column(TS, nullable=False)
    end_time: Mapped[datetime] = mapped_column(TS, nullable=False)
    initial_balance: Mapped[Decimal] = mapped_column(Money, nullable=False)
    final_balance: Mapped[Decimal] = mapped_column(Money, nullable=False)
    net_return: Mapped[Decimal] = mapped_column(Money, nullable=False)
    max_drawdown: Mapped[Decimal | None] = mapped_column(Money)
    total_trades: Mapped[int] = mapped_column(Integer, nullable=False)
    verdict: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    metrics: Mapped[dict] = mapped_column(JSONB, nullable=False)
    details: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = _created()

    __table_args__ = (
        CheckConstraint("mode IN ('spot', 'futures')", name="mode_valid"),
        CheckConstraint("status IN ('completed', 'failed')", name="status_valid"),
        CheckConstraint("end_time > start_time", name="time_order"),
        CheckConstraint("total_trades >= 0", name="trades_nonnegative"),
        Index(None, "strategy", "period", "mode", "variant"),
        Index(None, "protocol_hash"),
        Index(None, "result_fingerprint"),
    )


# ================================================================= system events
class SystemEvent(Base):
    __tablename__ = "system_events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    severity: Mapped[str] = mapped_column(String(8), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = _created()

    __table_args__ = (
        CheckConstraint("severity IN ('debug', 'info', 'warning', 'error', 'critical')", name="severity_valid"),
        Index(None, "created_at"),
        Index(None, "event_type", "created_at"),
    )


__all__ = ["Base", "BacktestRun", "MarketCandle", "PaperAccount", "PaperDecision", "PaperEvent", "PaperFill",
           "PaperOrder", "PaperState", "PaperTrade", "PortfolioSnapshot", "SystemEvent", "TradingSignal"]
