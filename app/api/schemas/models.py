"""Response schemas for every resource."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from app.api.schemas.common import Schema


class Health(Schema):
    status: str
    service: str
    version: str
    time: datetime
    read_only: bool
    real_orders: bool


class DatabaseHealth(Schema):
    status: str
    database: str
    revision: str | None
    expected_revision: str | None


class Series(Schema):
    symbol: str
    timeframe: str
    candles: int
    first_open_time: datetime
    last_open_time: datetime


class Candle(Schema):
    symbol: str
    timeframe: str
    open_time: datetime
    close_time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal


class SignalSummary(Schema):
    signal_id: str
    symbol: str
    timeframe: str
    direction: str
    signal_time: datetime
    valid_until: datetime | None
    confidence: str | None
    entry_price: Decimal | None
    stop_loss: Decimal | None
    take_profit: Decimal | None
    risk_reward: Decimal | None
    risk_reward_net: Decimal | None
    strategy: str
    status: str
    model_id: str | None
    engine_version: str | None
    config_id: str | None
    feature_schema_id: str | None
    content_hash: str | None
    created_at: datetime


class SignalDetail(SignalSummary):
    evidence: dict


class Account(Schema):
    name: str
    mode: str
    strategy: str
    symbol: str
    timeframe: str
    initial_balance: Decimal
    backtest_config_id: str
    risk_config_id: str
    real_orders: bool
    created_at: datetime


class Snapshot(Schema):
    timestamp: datetime
    cash: Decimal
    equity: Decimal
    realized_pnl: Decimal
    unrealized_pnl: Decimal
    exposure: Decimal
    drawdown: Decimal
    open_position_count: int


class SnapshotDetail(Snapshot):
    open_positions: list


class PortfolioAccount(Schema):
    account: Account
    last_processed_close: datetime | None
    kill_switch: str | None
    latest_snapshot: SnapshotDetail | None
    health: dict | None


class Portfolio(Schema):
    accounts: list[PortfolioAccount]


class BacktestSummary(Schema):
    run_id: str
    strategy: str
    symbol: str
    timeframe: str
    mode: str
    period: str | None
    variant: str | None
    protocol_version: str | None
    protocol_hash: str | None
    dataset_id: str | None
    dataset_fingerprint: str | None
    result_fingerprint: str | None
    backtest_config_id: str | None
    risk_config_id: str | None
    start_time: datetime
    end_time: datetime
    initial_balance: Decimal
    final_balance: Decimal
    net_return: Decimal
    max_drawdown: Decimal | None
    total_trades: int
    verdict: str | None
    status: str
    created_at: datetime


class BacktestDetail(BacktestSummary):
    source: str
    code_commit: str | None
    experiment_id: str | None
    metrics: dict
    details: dict


class Order(Schema):
    account: str
    order_id: str
    signal_id: str | None
    position_id: str | None
    kind: str
    symbol: str
    side: str
    order_type: str
    quantity: Decimal
    price: Decimal | None
    stop_loss: Decimal | None
    status: str
    status_code: str | None
    submitted_time: datetime
    created_at: datetime
    updated_at: datetime
    simulated: bool = True


class Fill(Schema):
    account: str
    fill_id: str
    order_id: str | None
    position_id: str
    reason: str
    symbol: str
    side: str
    quantity: Decimal
    market_price: Decimal
    fill_price: Decimal
    fee: Decimal
    slippage: Decimal
    intrabar: bool
    filled_at: datetime
    simulated: bool = True
