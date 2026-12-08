"""Initial Phase 10 schema: market data, signals, paper accounts (state, events, decisions, orders, fills,
trades, portfolio snapshots), backtest runs, system events.

Created by autogenerate from app/db/models.py, then reviewed. A test checks that models and migrations do not
diverge. downgrade() drops ONLY the tables created here; it never touches files (Parquet cache, SQLite paper
stores, reports) or any other table.

Revision ID: 0001
Revises: 
Create Date: 2026-12-08 15:31:28.115642+00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = '0001'
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('backtest_runs',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('run_id', sa.String(length=64), nullable=False),
    sa.Column('import_key', sa.String(length=128), nullable=True),
    sa.Column('strategy', sa.String(length=64), nullable=False),
    sa.Column('symbol', sa.String(length=32), nullable=False),
    sa.Column('timeframe', sa.String(length=8), nullable=False),
    sa.Column('mode', sa.String(length=8), nullable=False),
    sa.Column('period', sa.String(length=32), nullable=True),
    sa.Column('variant', sa.String(length=32), nullable=True),
    sa.Column('protocol_version', sa.String(length=64), nullable=True),
    sa.Column('protocol_hash', sa.String(length=64), nullable=True),
    sa.Column('dataset_id', sa.String(length=128), nullable=True),
    sa.Column('dataset_fingerprint', sa.String(length=64), nullable=True),
    sa.Column('result_fingerprint', sa.String(length=64), nullable=True),
    sa.Column('experiment_id', sa.String(length=64), nullable=True),
    sa.Column('backtest_config_id', sa.String(length=32), nullable=True),
    sa.Column('risk_config_id', sa.String(length=32), nullable=True),
    sa.Column('code_commit', sa.String(length=64), nullable=True),
    sa.Column('start_time', sa.DateTime(timezone=True), nullable=False),
    sa.Column('end_time', sa.DateTime(timezone=True), nullable=False),
    sa.Column('initial_balance', sa.Numeric(), nullable=False),
    sa.Column('final_balance', sa.Numeric(), nullable=False),
    sa.Column('net_return', sa.Numeric(), nullable=False),
    sa.Column('max_drawdown', sa.Numeric(), nullable=True),
    sa.Column('total_trades', sa.Integer(), nullable=False),
    sa.Column('verdict', sa.String(length=64), nullable=True),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('source', sa.Text(), nullable=False),
    sa.Column('metrics', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('details', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("mode IN ('spot', 'futures')", name=op.f('ck_backtest_runs_mode_valid')),
    sa.CheckConstraint("status IN ('completed', 'failed')", name=op.f('ck_backtest_runs_status_valid')),
    sa.CheckConstraint('end_time > start_time', name=op.f('ck_backtest_runs_time_order')),
    sa.CheckConstraint('total_trades >= 0', name=op.f('ck_backtest_runs_trades_nonnegative')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_backtest_runs')),
    sa.UniqueConstraint('import_key', name=op.f('uq_backtest_runs_import_key')),
    sa.UniqueConstraint('run_id', name=op.f('uq_backtest_runs_run_id'))
    )
    op.create_index(op.f('ix_backtest_runs_protocol_hash'), 'backtest_runs', ['protocol_hash'], unique=False)
    op.create_index(op.f('ix_backtest_runs_result_fingerprint'), 'backtest_runs', ['result_fingerprint'], unique=False)
    op.create_index(op.f('ix_backtest_runs_strategy_period_mode_variant'), 'backtest_runs', ['strategy', 'period', 'mode', 'variant'], unique=False)
    op.create_table('market_candles',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('symbol', sa.String(length=32), nullable=False),
    sa.Column('timeframe', sa.String(length=8), nullable=False),
    sa.Column('open_time', sa.DateTime(timezone=True), nullable=False),
    sa.Column('close_time', sa.DateTime(timezone=True), nullable=False),
    sa.Column('open', sa.Numeric(), nullable=False),
    sa.Column('high', sa.Numeric(), nullable=False),
    sa.Column('low', sa.Numeric(), nullable=False),
    sa.Column('close', sa.Numeric(), nullable=False),
    sa.Column('volume', sa.Numeric(), nullable=False),
    sa.Column('source', sa.String(length=32), server_default='binance', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('close_time > open_time', name=op.f('ck_market_candles_time_order')),
    sa.CheckConstraint('low > 0 AND high >= low AND high >= open AND high >= close AND low <= open AND low <= close', name=op.f('ck_market_candles_ohlc_valid')),
    sa.CheckConstraint('volume >= 0', name=op.f('ck_market_candles_volume_nonnegative')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_market_candles')),
    sa.UniqueConstraint('symbol', 'timeframe', 'open_time', name=op.f('uq_market_candles_symbol_timeframe_open_time'))
    )
    op.create_table('paper_accounts',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('name', sa.String(length=64), nullable=False),
    sa.Column('mode', sa.String(length=8), nullable=False),
    sa.Column('strategy', sa.String(length=64), nullable=False),
    sa.Column('symbol', sa.String(length=32), nullable=False),
    sa.Column('timeframe', sa.String(length=8), nullable=False),
    sa.Column('initial_balance', sa.Numeric(), nullable=False),
    sa.Column('backtest_config_id', sa.String(length=32), nullable=False),
    sa.Column('risk_config_id', sa.String(length=32), nullable=False),
    sa.Column('real_orders', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('meta', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("mode IN ('spot', 'futures')", name=op.f('ck_paper_accounts_mode_valid')),
    sa.CheckConstraint("name ~ '^[A-Za-z0-9_.-]+$'", name=op.f('ck_paper_accounts_name_valid')),
    sa.CheckConstraint('initial_balance > 0', name=op.f('ck_paper_accounts_balance_positive')),
    sa.CheckConstraint('real_orders = false', name=op.f('ck_paper_accounts_paper_only')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_paper_accounts')),
    sa.UniqueConstraint('name', name=op.f('uq_paper_accounts_name'))
    )
    op.create_table('system_events',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('event_type', sa.String(length=64), nullable=False),
    sa.Column('severity', sa.String(length=8), nullable=False),
    sa.Column('message', sa.Text(), nullable=False),
    sa.Column('metadata', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("severity IN ('debug', 'info', 'warning', 'error', 'critical')", name=op.f('ck_system_events_severity_valid')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_system_events'))
    )
    op.create_index(op.f('ix_system_events_created_at'), 'system_events', ['created_at'], unique=False)
    op.create_index(op.f('ix_system_events_event_type_created_at'), 'system_events', ['event_type', 'created_at'], unique=False)
    op.create_table('trading_signals',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('signal_id', sa.String(length=200), nullable=False),
    sa.Column('content_hash', sa.String(length=64), nullable=True),
    sa.Column('symbol', sa.String(length=32), nullable=False),
    sa.Column('timeframe', sa.String(length=8), nullable=False),
    sa.Column('direction', sa.String(length=8), nullable=False),
    sa.Column('signal_time', sa.DateTime(timezone=True), nullable=False),
    sa.Column('valid_until', sa.DateTime(timezone=True), nullable=True),
    sa.Column('confidence', sa.String(length=16), nullable=True),
    sa.Column('entry_price', sa.Numeric(), nullable=True),
    sa.Column('stop_loss', sa.Numeric(), nullable=True),
    sa.Column('take_profit', sa.Numeric(), nullable=True),
    sa.Column('risk_reward', sa.Numeric(), nullable=True),
    sa.Column('risk_reward_net', sa.Numeric(), nullable=True),
    sa.Column('strategy', sa.String(length=64), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('engine_version', sa.String(length=64), nullable=True),
    sa.Column('config_id', sa.String(length=64), nullable=True),
    sa.Column('feature_schema_id', sa.String(length=128), nullable=True),
    sa.Column('model_id', sa.String(length=128), nullable=True),
    sa.Column('evidence', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("direction IN ('BUY', 'SELL', 'HOLD')", name=op.f('ck_trading_signals_direction_valid')),
    sa.CheckConstraint("status IN ('actionable', 'hold')", name=op.f('ck_trading_signals_status_valid')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_trading_signals')),
    sa.UniqueConstraint('signal_id', name=op.f('uq_trading_signals_signal_id'))
    )
    op.create_index(op.f('ix_trading_signals_strategy_signal_time'), 'trading_signals', ['strategy', 'signal_time'], unique=False)
    op.create_index(op.f('ix_trading_signals_symbol_timeframe_signal_time'), 'trading_signals', ['symbol', 'timeframe', 'signal_time'], unique=False)
    op.create_table('paper_decisions',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('account_id', sa.BigInteger(), nullable=False),
    sa.Column('close_time', sa.DateTime(timezone=True), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=True),
    sa.Column('direction', sa.String(length=8), nullable=True),
    sa.Column('signal_id', sa.String(length=200), nullable=True),
    sa.Column('outcome', sa.String(length=32), nullable=True),
    sa.Column('data', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.ForeignKeyConstraint(['account_id'], ['paper_accounts.id'], name=op.f('fk_paper_decisions_account_id_paper_accounts'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['signal_id'], ['trading_signals.signal_id'], name=op.f('fk_paper_decisions_signal_id_trading_signals'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_paper_decisions')),
    sa.UniqueConstraint('account_id', 'close_time', name=op.f('uq_paper_decisions_account_id_close_time'))
    )
    op.create_index(op.f('ix_paper_decisions_signal_id'), 'paper_decisions', ['signal_id'], unique=False)
    op.create_table('paper_events',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('account_id', sa.BigInteger(), nullable=False),
    sa.Column('seq', sa.BigInteger(), nullable=False),
    sa.Column('event_time', sa.DateTime(timezone=True), nullable=False),
    sa.Column('kind', sa.String(length=32), nullable=False),
    sa.Column('data', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('recorded_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('seq >= 0', name=op.f('ck_paper_events_seq_nonnegative')),
    sa.ForeignKeyConstraint(['account_id'], ['paper_accounts.id'], name=op.f('fk_paper_events_account_id_paper_accounts'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_paper_events')),
    sa.UniqueConstraint('account_id', 'seq', name=op.f('uq_paper_events_account_id_seq'))
    )
    op.create_index(op.f('ix_paper_events_account_id_kind_event_time'), 'paper_events', ['account_id', 'kind', 'event_time'], unique=False)
    op.create_table('paper_orders',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('account_id', sa.BigInteger(), nullable=False),
    sa.Column('order_id', sa.String(length=240), nullable=False),
    sa.Column('signal_id', sa.String(length=200), nullable=True),
    sa.Column('position_id', sa.String(length=240), nullable=True),
    sa.Column('kind', sa.String(length=8), nullable=False),
    sa.Column('symbol', sa.String(length=32), nullable=False),
    sa.Column('side', sa.String(length=4), nullable=False),
    sa.Column('order_type', sa.String(length=8), nullable=False),
    sa.Column('quantity', sa.Numeric(), nullable=False),
    sa.Column('price', sa.Numeric(), nullable=True),
    sa.Column('stop_loss', sa.Numeric(), nullable=True),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('status_code', sa.String(length=64), nullable=True),
    sa.Column('submitted_time', sa.DateTime(timezone=True), nullable=False),
    sa.Column('data', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("kind = 'exit' OR signal_id IS NOT NULL", name=op.f('ck_paper_orders_entry_has_signal')),
    sa.CheckConstraint("kind IN ('entry', 'exit')", name=op.f('ck_paper_orders_kind_valid')),
    sa.CheckConstraint("order_type IN ('market', 'limit')", name=op.f('ck_paper_orders_type_valid')),
    sa.CheckConstraint("side IN ('BUY', 'SELL')", name=op.f('ck_paper_orders_side_valid')),
    sa.CheckConstraint("status IN ('submitted', 'filled', 'partially_filled', 'rejected', 'cancelled')", name=op.f('ck_paper_orders_status_valid')),
    sa.CheckConstraint('quantity > 0', name=op.f('ck_paper_orders_quantity_positive')),
    sa.ForeignKeyConstraint(['account_id'], ['paper_accounts.id'], name=op.f('fk_paper_orders_account_id_paper_accounts'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['signal_id'], ['trading_signals.signal_id'], name=op.f('fk_paper_orders_signal_id_trading_signals'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_paper_orders')),
    sa.UniqueConstraint('account_id', 'order_id', name=op.f('uq_paper_orders_account_id_order_id'))
    )
    op.create_index(op.f('ix_paper_orders_account_id_status_submitted_time'), 'paper_orders', ['account_id', 'status', 'submitted_time'], unique=False)
    op.create_table('paper_state',
    sa.Column('account_id', sa.BigInteger(), nullable=False),
    sa.Column('last_close_time', sa.DateTime(timezone=True), nullable=True),
    sa.Column('state', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('health', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('health_updated_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['account_id'], ['paper_accounts.id'], name=op.f('fk_paper_state_account_id_paper_accounts'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('account_id', name=op.f('pk_paper_state'))
    )
    op.create_table('paper_trades',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('account_id', sa.BigInteger(), nullable=False),
    sa.Column('position_id', sa.String(length=240), nullable=False),
    sa.Column('symbol', sa.String(length=32), nullable=False),
    sa.Column('side', sa.String(length=4), nullable=False),
    sa.Column('entry_time', sa.DateTime(timezone=True), nullable=False),
    sa.Column('exit_time', sa.DateTime(timezone=True), nullable=False),
    sa.Column('quantity', sa.Numeric(), nullable=False),
    sa.Column('entry_price', sa.Numeric(), nullable=False),
    sa.Column('avg_exit_price', sa.Numeric(), nullable=False),
    sa.Column('fees', sa.Numeric(), nullable=False),
    sa.Column('slippage', sa.Numeric(), nullable=False),
    sa.Column('funding', sa.Numeric(), nullable=False),
    sa.Column('net_pnl', sa.Numeric(), nullable=False),
    sa.Column('r_multiple', sa.Numeric(), nullable=True),
    sa.Column('signal_id', sa.String(length=200), nullable=True),
    sa.Column('data', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.CheckConstraint('exit_time >= entry_time', name=op.f('ck_paper_trades_time_order')),
    sa.ForeignKeyConstraint(['account_id'], ['paper_accounts.id'], name=op.f('fk_paper_trades_account_id_paper_accounts'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_paper_trades')),
    sa.UniqueConstraint('account_id', 'position_id', name=op.f('uq_paper_trades_account_id_position_id'))
    )
    op.create_index(op.f('ix_paper_trades_account_id_exit_time'), 'paper_trades', ['account_id', 'exit_time'], unique=False)
    op.create_table('portfolio_snapshots',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('account_id', sa.BigInteger(), nullable=False),
    sa.Column('timestamp', sa.DateTime(timezone=True), nullable=False),
    sa.Column('cash', sa.Numeric(), nullable=False),
    sa.Column('equity', sa.Numeric(), nullable=False),
    sa.Column('realized_pnl', sa.Numeric(), nullable=False),
    sa.Column('unrealized_pnl', sa.Numeric(), nullable=False),
    sa.Column('exposure', sa.Numeric(), nullable=False),
    sa.Column('drawdown', sa.Numeric(), nullable=False),
    sa.Column('open_position_count', sa.Integer(), nullable=False),
    sa.Column('open_positions', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.CheckConstraint('drawdown >= 0 AND open_position_count >= 0', name=op.f('ck_portfolio_snapshots_values_valid')),
    sa.ForeignKeyConstraint(['account_id'], ['paper_accounts.id'], name=op.f('fk_portfolio_snapshots_account_id_paper_accounts'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_portfolio_snapshots')),
    sa.UniqueConstraint('account_id', 'timestamp', name=op.f('uq_portfolio_snapshots_account_id_timestamp'))
    )
    op.create_table('paper_fills',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('account_id', sa.BigInteger(), nullable=False),
    sa.Column('fill_id', sa.String(length=120), nullable=False),
    sa.Column('event_seq', sa.BigInteger(), nullable=False),
    sa.Column('order_id', sa.String(length=240), nullable=True),
    sa.Column('position_id', sa.String(length=240), nullable=False),
    sa.Column('reason', sa.String(length=32), nullable=False),
    sa.Column('symbol', sa.String(length=32), nullable=False),
    sa.Column('side', sa.String(length=4), nullable=False),
    sa.Column('quantity', sa.Numeric(), nullable=False),
    sa.Column('market_price', sa.Numeric(), nullable=False),
    sa.Column('fill_price', sa.Numeric(), nullable=False),
    sa.Column('fee', sa.Numeric(), nullable=False),
    sa.Column('slippage', sa.Numeric(), nullable=False),
    sa.Column('intrabar', sa.Boolean(), nullable=False),
    sa.Column('filled_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("order_id IS NOT NULL OR reason IN ('stop_loss', 'take_profit', 'liquidation')", name=op.f('ck_paper_fills_order_or_level')),
    sa.CheckConstraint("side IN ('BUY', 'SELL')", name=op.f('ck_paper_fills_side_valid')),
    sa.CheckConstraint('quantity > 0 AND fill_price > 0 AND fee >= 0 AND slippage >= 0', name=op.f('ck_paper_fills_amounts_valid')),
    sa.ForeignKeyConstraint(['account_id', 'event_seq'], ['paper_events.account_id', 'paper_events.seq'], name='fk_paper_fills_event', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['account_id', 'order_id'], ['paper_orders.account_id', 'paper_orders.order_id'], name='fk_paper_fills_order', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['account_id'], ['paper_accounts.id'], name=op.f('fk_paper_fills_account_id_paper_accounts'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_paper_fills')),
    sa.UniqueConstraint('account_id', 'event_seq', name=op.f('uq_paper_fills_account_id_event_seq')),
    sa.UniqueConstraint('account_id', 'fill_id', name=op.f('uq_paper_fills_account_id_fill_id'))
    )
    op.create_index(op.f('ix_paper_fills_account_id_filled_at'), 'paper_fills', ['account_id', 'filled_at'], unique=False)
    op.create_index(op.f('ix_paper_fills_account_id_position_id'), 'paper_fills', ['account_id', 'position_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_paper_fills_account_id_position_id'), table_name='paper_fills')
    op.drop_index(op.f('ix_paper_fills_account_id_filled_at'), table_name='paper_fills')
    op.drop_table('paper_fills')
    op.drop_table('portfolio_snapshots')
    op.drop_index(op.f('ix_paper_trades_account_id_exit_time'), table_name='paper_trades')
    op.drop_table('paper_trades')
    op.drop_table('paper_state')
    op.drop_index(op.f('ix_paper_orders_account_id_status_submitted_time'), table_name='paper_orders')
    op.drop_table('paper_orders')
    op.drop_index(op.f('ix_paper_events_account_id_kind_event_time'), table_name='paper_events')
    op.drop_table('paper_events')
    op.drop_index(op.f('ix_paper_decisions_signal_id'), table_name='paper_decisions')
    op.drop_table('paper_decisions')
    op.drop_index(op.f('ix_trading_signals_symbol_timeframe_signal_time'), table_name='trading_signals')
    op.drop_index(op.f('ix_trading_signals_strategy_signal_time'), table_name='trading_signals')
    op.drop_table('trading_signals')
    op.drop_index(op.f('ix_system_events_event_type_created_at'), table_name='system_events')
    op.drop_index(op.f('ix_system_events_created_at'), table_name='system_events')
    op.drop_table('system_events')
    op.drop_table('paper_accounts')
    op.drop_table('market_candles')
    op.drop_index(op.f('ix_backtest_runs_strategy_period_mode_variant'), table_name='backtest_runs')
    op.drop_index(op.f('ix_backtest_runs_result_fingerprint'), table_name='backtest_runs')
    op.drop_index(op.f('ix_backtest_runs_protocol_hash'), table_name='backtest_runs')
    op.drop_table('backtest_runs')
