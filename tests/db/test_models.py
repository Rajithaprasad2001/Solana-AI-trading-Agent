"""Schema integrity: uniqueness, foreign keys, checks, exact decimals, UTC times, transactions, read-only
sessions and the importers (idempotent, conflicts refused)."""

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pandas as pd
import pytest
from sqlalchemy import func, insert, select, text
from sqlalchemy.exc import IntegrityError, InternalError, ProgrammingError

from app.db.importers import ImportConflict, import_backtest_results, import_candles
from app.db.models import (BacktestRun, MarketCandle, PaperAccount, PaperEvent, PaperFill, PaperOrder,
                           SystemEvent, TradingSignal)
from app.db.session import session_scope
from app.db.timeutil import dt_to_ms, ms_to_dt

pytestmark = pytest.mark.postgres

T = datetime(2026, 1, 1, tzinfo=timezone.utc)


def candle(i=0, **kw):
    row = dict(symbol="SOL/USDT", timeframe="1h", open_time=T + timedelta(hours=i),
               close_time=T + timedelta(hours=i + 1), open=Decimal("100"), high=Decimal("101"), low=Decimal("99"),
               close=Decimal("100.5"), volume=Decimal("10"))
    row.update(kw)
    return row


def account(s, name="acct", **kw):
    values = dict(name=name, mode="spot", strategy="test", symbol="SOL/USDT", timeframe="1h",
                  initial_balance=Decimal("10000"), backtest_config_id="b", risk_config_id="r", meta={})
    values.update(kw)
    return s.scalar(insert(PaperAccount).values(**values).returning(PaperAccount.id))


def sig(s, signal_id="sig:1", **kw):
    values = dict(signal_id=signal_id, symbol="SOL/USDT", timeframe="1h", direction="BUY", signal_time=T,
                  strategy="test", status="actionable", evidence={"x": 1})
    values.update(kw)
    s.execute(insert(TradingSignal).values(**values))


def order(acc, order_id="ord:sig:1", signal_id="sig:1", **kw):
    values = dict(account_id=acc, order_id=order_id, signal_id=signal_id, kind="entry", symbol="SOL/USDT",
                  side="BUY", order_type="market", quantity=Decimal("1"), status="submitted", submitted_time=T,
                  data={})
    values.update(kw)
    return values


def refused(engine, fn, exc=IntegrityError):
    with pytest.raises(exc):
        with session_scope(engine) as s:
            fn(s)


# ----------------------------------------------------------------- constraints
def test_unique_candle_constraint(engine):
    with session_scope(engine) as s:
        s.execute(insert(MarketCandle).values(**candle()))
    refused(engine, lambda s: s.execute(insert(MarketCandle).values(**candle(close=Decimal("1")))))
    with session_scope(engine) as s:
        s.execute(insert(MarketCandle).values(**candle(timeframe="4h", close_time=T + timedelta(hours=4))))
        assert s.scalar(select(func.count()).select_from(MarketCandle)) == 2


@pytest.mark.parametrize("bad", [dict(high=Decimal("98")), dict(low=Decimal("0")), dict(volume=Decimal("-1")),
                                 dict(close_time=T)])
def test_invalid_candles_are_refused(engine, bad):
    refused(engine, lambda s: s.execute(insert(MarketCandle).values(**candle(**bad))))


def test_duplicate_signal_is_refused(engine):
    with session_scope(engine) as s:
        sig(s)
    refused(engine, lambda s: sig(s))


def test_duplicate_order_is_refused_per_account_but_ids_may_repeat_across_accounts(engine):
    with session_scope(engine) as s:
        sig(s)
        a, b = account(s, "a"), account(s, "b")
        s.execute(insert(PaperOrder).values(**order(a)))
        s.execute(insert(PaperOrder).values(**order(b)))        # same deterministic id, other account: allowed
    refused(engine, lambda s: s.execute(insert(PaperOrder).values(**order(a))))


def test_foreign_keys(engine):
    with session_scope(engine) as s:
        acc = account(s)
    # entry order for an unknown signal
    refused(engine, lambda s: s.execute(insert(PaperOrder).values(**order(acc, signal_id="sig:unknown"))))
    # order of an unknown account
    with session_scope(engine) as s:
        sig(s)
    refused(engine, lambda s: s.execute(insert(PaperOrder).values(**order(999))))
    # fill for an unknown order / unknown event
    with session_scope(engine) as s:
        s.execute(insert(PaperEvent).values(account_id=acc, seq=1, event_time=T, kind="order_filled", data={}))
    fill = dict(account_id=acc, fill_id="f1", event_seq=1, order_id="ord:none", position_id="pos:1",
                reason="entry", symbol="SOL/USDT", side="BUY", quantity=Decimal("1"), market_price=Decimal("1"),
                fill_price=Decimal("1"), fee=Decimal("0"), slippage=Decimal("0"), intrabar=False, filled_at=T)
    refused(engine, lambda s: s.execute(insert(PaperFill).values(**fill)))
    refused(engine, lambda s: s.execute(insert(PaperFill).values(**{**fill, "order_id": None, "reason": "stop_loss",
                                                                     "event_seq": 99})))
    # an account with history cannot be deleted
    refused(engine, lambda s: s.execute(text("DELETE FROM paper_accounts")))


def test_entry_order_needs_a_signal_and_level_fills_need_no_order(engine):
    with session_scope(engine) as s:
        acc = account(s)
        s.execute(insert(PaperEvent).values(account_id=acc, seq=1, event_time=T, kind="stop_loss", data={}))
        s.execute(insert(PaperFill).values(
            account_id=acc, fill_id="f1", event_seq=1, order_id=None, position_id="pos:1", reason="stop_loss",
            symbol="SOL/USDT", side="SELL", quantity=Decimal("1"), market_price=Decimal("1"),
            fill_price=Decimal("1"), fee=Decimal("0"), slippage=Decimal("0"), intrabar=True, filled_at=T))
    refused(engine, lambda s: s.execute(insert(PaperOrder).values(**order(acc, signal_id=None))))


def test_paper_accounts_can_never_be_real(engine):
    refused(engine, lambda s: account(s, real_orders=True))
    refused(engine, lambda s: account(s, name="bad name;"))
    refused(engine, lambda s: account(s, mode="margin"))


# -------------------------------------------------------------- values & time
def test_decimal_precision_is_exact(engine):
    values = [Decimal("0.000000000000000000000000001"), Decimal("123456789012345678.123456789012345678"),
              Decimal("95.537745"), Decimal("1E-18"), Decimal("-112.62")]
    with session_scope(engine) as s:
        acc = account(s)
        for i, v in enumerate(values):
            s.execute(insert(SystemEvent).values(event_type="t", severity="info", message=str(i), metadata_={}))
        s.execute(text("CREATE TEMP TABLE d (v numeric)"))
        for v in values:
            s.execute(text("INSERT INTO d VALUES (:v)"), {"v": v})
        got = [r[0] for r in s.execute(text("SELECT v FROM d"))]
        assert got == values and all(isinstance(g, Decimal) for g in got)
        assert s.scalar(select(PaperAccount.initial_balance).where(PaperAccount.id == acc)) == Decimal("10000")


def test_timestamps_round_trip_exactly_in_utc(engine):
    ms = 1796666400123
    with session_scope(engine) as s:
        s.execute(insert(MarketCandle).values(**candle(open_time=ms_to_dt(ms), close_time=ms_to_dt(ms + 3600_000))))
    with session_scope(engine) as s:
        got = s.scalar(select(MarketCandle.open_time))
    assert got.utcoffset() == timedelta(0) and dt_to_ms(got) == ms
    with pytest.raises(ValueError):
        dt_to_ms(datetime(2026, 1, 1))


# ---------------------------------------------------------------- transactions
def test_transaction_rollback_saves_nothing(engine):
    with pytest.raises(RuntimeError):
        with session_scope(engine) as s:
            s.execute(insert(MarketCandle).values(**candle(0)))
            s.execute(insert(MarketCandle).values(**candle(1)))
            raise RuntimeError("crash in the middle of a batch")
    with session_scope(engine) as s:
        assert s.scalar(select(func.count()).select_from(MarketCandle)) == 0


def test_read_only_session_refuses_writes(engine):
    with pytest.raises((InternalError, ProgrammingError)) as exc:
        with session_scope(engine, read_only=True) as s:
            s.execute(insert(MarketCandle).values(**candle()))
    assert "read-only" in str(exc.value).lower()


# ------------------------------------------------------------------- importers
def _frame(n=5, start_ms=1767225600000, bump=0.0):
    return pd.DataFrame({"timestamp": [start_ms + i * 3600_000 for i in range(n)],
                         "open": [100.1] * n, "high": [101.25] * n, "low": [99.5] * n,
                         "close": [100.75 + bump] * n, "volume": [1234.567] * n})


def test_candle_import_is_idempotent_and_exact(engine):
    first = import_candles(engine, _frame(), symbol="SOL/USDT", timeframe="1h")
    again = import_candles(engine, _frame(7), symbol="SOL/USDT", timeframe="1h")
    assert (first.inserted, again.inserted, again.already_stored) == (5, 2, 5)
    with session_scope(engine) as s:
        row = s.execute(select(MarketCandle).order_by(MarketCandle.open_time)).scalars().first()
    assert (row.open, row.high, row.volume) == (Decimal("100.1"), Decimal("101.25"), Decimal("1234.567"))
    assert row.close_time - row.open_time == timedelta(hours=1)


def test_conflicting_candle_import_is_rolled_back(engine):
    import_candles(engine, _frame(3), symbol="SOL/USDT", timeframe="1h")
    with pytest.raises(ImportConflict):
        import_candles(engine, _frame(6, bump=0.5), symbol="SOL/USDT", timeframe="1h")
    with session_scope(engine) as s:          # nothing overwritten, nothing of the batch kept
        assert s.scalar(select(func.count()).select_from(MarketCandle)) == 3
        assert {c for (c,) in s.execute(select(MarketCandle.close))} == {Decimal("100.75")}


def _results(tmp_path, name="r.json", note="x"):
    run = {"strategy": "ml_smc", "mode": "spot", "period": "test", "variant": "configured",
           "start": "2026-03-06T16:00:00Z", "end": "2026-12-07T18:00:00Z", "result_fingerprint": "f" * 64,
           "backtest_config_id": "b", "risk_config_id": "r", "experiment_id": "e",
           "metrics": {"initial_balance": 10000.0, "final_balance": 9887.38, "net_return": -0.011262,
                       "max_drawdown": 0.046578, "trades": 15, "verdict": {"code": "insufficient_trades"}}}
    p = tmp_path / name
    p.write_text(json.dumps({"protocol_sha256": "a" * 64, "snapshot_fingerprint": "c" * 64, "note": note,
                             "runs": [run]}))
    return p


def test_backtest_runs_get_unique_ids_and_reimport_is_a_no_op(engine, tmp_path):
    p = _results(tmp_path)
    one = import_backtest_results(engine, p)
    two = import_backtest_results(engine, p)
    assert (one.inserted, two.inserted, two.already_imported) == (1, 0, 1)
    # the SAME configuration and result from another execution is a new run (history is kept)
    three = import_backtest_results(engine, _results(tmp_path, "r2.json", note="second execution"))
    assert three.inserted == 1
    with session_scope(engine) as s:
        rows = s.execute(select(BacktestRun)).scalars().all()
    assert len(rows) == 2 and len({r.run_id for r in rows}) == 2
    assert {r.result_fingerprint for r in rows} == {"f" * 64} and {r.protocol_hash for r in rows} == {"a" * 64}
    r = rows[0]
    assert (r.final_balance, r.net_return, r.total_trades, r.verdict) == (
        Decimal("9887.38"), Decimal("-0.011262"), 15, "insufficient_trades")
    refused(engine, lambda s: s.execute(insert(BacktestRun).values(
        **{c.key: getattr(r, c.key) for c in BacktestRun.__table__.columns if c.key not in ("id", "import_key")})))
