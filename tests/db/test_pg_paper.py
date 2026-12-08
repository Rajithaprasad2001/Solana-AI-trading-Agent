"""PostgreSQL paper store: equivalence with the SQLite store (and the backtester), restart recovery, crash
rollback, duplicate prevention, single writer, persisted kill switch, orders / fills / signals records."""

import json
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.backtest.config import BacktestConfig
from app.db.models import PaperFill, PaperOrder, PortfolioSnapshot, TradingSignal
from app.db.session import session_scope
from app.paper.monitor import status
from app.paper.pg_store import PostgresPaperStore, lock_key
from app.paper.store import PaperStore, StoreError, StoreLocked
from app.paper.trader import PaperTrader
from tests.backtest.helpers import H, T0, run, sim
from tests.backtest.test_paper import _data

pytestmark = pytest.mark.postgres
CHUNKS = (slice(0, 50), slice(50, 51), slice(51, 170), slice(170, None))


def pg_setup(engine, name="acct", mode="spot", enable=True):
    store = PostgresPaperStore(engine, name)
    trader = PaperTrader.create(store, config=BacktestConfig(mode=mode), start_after_close_ts=T0, strategy="test")
    if enable:
        trader.command("enable", by="tester", reason="paper test", now_ms=T0)
    return store, trader


def sqlite_setup(tmp_path, name="acct", mode="spot"):
    store = PaperStore(tmp_path / f"{name}.sqlite")
    trader = PaperTrader.create(store, config=BacktestConfig(mode=mode), start_after_close_ts=T0, strategy="test")
    trader.command("enable", by="tester", reason="paper test", now_ms=T0)
    return store, trader


def _events(store):
    return [json.loads(e) for e in store.tail_events(10**9)]


def _status(store, now):
    st = status(store, now_ms=now)
    st["account"].pop("store")
    st.pop("health")
    return st


@pytest.mark.parametrize("mode", ["spot", "futures"])
def test_postgres_store_equals_sqlite_store_and_the_backtester(engine, tmp_path, mode):
    df, rows, sigs = _data()
    ref = sim(mode)
    run(ref, rows, sigs)
    lite, _ = sqlite_setup(tmp_path, mode=mode)
    pg, _ = pg_setup(engine, mode=mode)
    for chunk in CHUNKS:                                   # several "processes" on each store
        PaperTrader(lite).process(rows[chunk], sigs)
        PaperTrader(pg).process(rows[chunk], sigs)
    assert pg.load_state() == lite.load_state()
    assert pg.load_state()[1]["account"] == ref.to_state()["account"]
    assert pg.meta()["backtest_config_id"] == lite.meta()["backtest_config_id"]
    assert _events(pg) == _events(lite) and _events(pg)
    assert pg.recent_trades(10**6) == lite.recent_trades(10**6) and pg.recent_trades(1)
    assert [(t, Decimal(e)) for t, e in pg.equity_series()] == [(t, Decimal(e)) for t, e in lite.equity_series()]
    assert pg.latest_decision() == lite.latest_decision()
    assert pg.count("events") == lite.count("events") and pg.count("orders") == lite.count("orders")
    now = rows[-1].close_ts
    assert _status(pg, now) == _status(lite, now)


def test_orders_fills_snapshots_and_signals_are_recorded(engine):
    df, rows, sigs = _data()
    pg, trader = pg_setup(engine)
    trader.process(rows, sigs)
    _, state = pg.load_state()
    with session_scope(engine) as s:
        statuses = dict(s.execute(select(PaperOrder.status, func.count()).group_by(PaperOrder.status)).all())
        fills = s.execute(select(PaperFill)).scalars().all()
        snaps = s.execute(select(PortfolioSnapshot).order_by(PortfolioSnapshot.timestamp)).scalars().all()
        n_signals = s.scalar(select(func.count()).select_from(TradingSignal))
        entry_orders = s.execute(select(PaperOrder).where(PaperOrder.kind == "entry")).scalars().all()
    assert statuses.get("filled") and "submitted" not in statuses or statuses["submitted"] <= 1
    reasons = {f.reason for f in fills}
    assert "entry" in reasons and reasons & {"stop_loss", "take_profit", "time_exit", "opposite_signal"}
    assert all(f.order_id is None for f in fills if f.reason in ("stop_loss", "take_profit"))
    assert all(f.order_id is not None for f in fills if f.reason == "entry")
    assert len({f.fill_id for f in fills}) == len(fills)
    assert all(o.signal_id for o in entry_orders) and n_signals >= len(entry_orders)
    assert len(snaps) == len(rows)
    last = snaps[-1]
    assert last.equity == last.cash + sum((Decimal(p["quantity"]) * rows[-1].close for p in last.open_positions),
                                          Decimal(0))
    assert last.realized_pnl == Decimal(state["account"]["realized_pnl"])
    assert last.unrealized_pnl == last.equity - Decimal("10000") - last.realized_pnl


def test_restart_recovery_and_reprocessing_is_a_no_op(engine):
    df, rows, sigs = _data()
    pg, trader = pg_setup(engine)
    trader.process(rows[:100], sigs)
    before = pg.count("events"), pg.load_state()
    out = PaperTrader(PostgresPaperStore(engine, "acct")).process(rows[:100], sigs)   # a restarted process
    assert out["processed"] == 0 and out["skipped"] == 100
    assert (pg.count("events"), pg.load_state()) == before
    out = PaperTrader(PostgresPaperStore(engine, "acct")).process(rows, sigs)
    assert out["processed"] == len(rows) - 100 and pg.load_state()[0] == rows[-1].close_ts


@pytest.mark.parametrize("where", ["events", "orders"])
def test_crash_mid_candle_rolls_back_the_whole_batch(engine, where):
    df, rows, sigs = _data()
    clean, t_clean = pg_setup(engine, name="clean")
    t_clean.process(rows, sigs)
    store, trader = pg_setup(engine, name="crashy")
    ref = sim()
    target = None
    for c in rows:
        n = len(ref.order_ids)
        ref.on_candle(c, sigs.get(c.close_ts))
        if len(ref.order_ids) > n:
            target = c
            break
    upto = rows.index(target)
    trader.process(rows[:upto], sigs)
    counts = {t: store.count(t) for t in ("events", "orders", "fills", "trades", "equity", "decisions")}
    with pytest.raises(RuntimeError, match="simulated crash"):
        PaperTrader(store).process([target], sigs, crash=where)
    assert store.load_state()[0] == rows[upto - 1].close_ts
    assert {t: store.count(t) for t in counts} == counts             # no partial batch
    PaperTrader(store).process(rows, sigs)
    assert store.load_state()[1]["account"] == clean.load_state()[1]["account"]
    assert _events(store) == _events(clean)


def test_duplicate_order_is_refused_and_nothing_is_written(engine):
    df, rows, sigs = _data()
    pg, trader = pg_setup(engine)
    trader.process(rows, sigs)
    with session_scope(engine) as s:
        o = s.execute(select(PaperOrder).limit(1)).scalar_one()
        dup = {**o.data, "order_kind": o.kind}
    last, state = pg.load_state()
    n = pg.count("orders")
    with pytest.raises(StoreError, match="uq_paper_orders_account_id_order_id"):
        pg.commit_candle(expected_last_ts=last, close_ts=last + H, state=state, events=[], orders=[dup],
                         trades=[], equity=None, decision=None)
    assert pg.load_state()[0] == last and pg.count("orders") == n


def test_duplicate_event_sequence_is_refused(engine):
    df, rows, sigs = _data()
    pg, trader = pg_setup(engine)
    trader.process(rows[:20], sigs)
    last, state = pg.load_state()
    old = _events(pg)[-1]
    with pytest.raises(StoreError, match="uq_paper_events_account_id_seq"):
        pg.commit_candle(expected_last_ts=last, close_ts=last + H, state=state, events=[old], orders=[],
                         trades=[], equity=None, decision=None)


def test_signal_with_changed_content_is_never_overwritten(engine):
    df, rows, sigs = _data()
    pg, trader = pg_setup(engine)
    trader.process(rows, sigs)
    with session_scope(engine) as s:
        stored = s.execute(select(TradingSignal).limit(1)).scalar_one()
    last, state = pg.load_state()
    forged = {**stored.evidence, "content_hash": "0" * 64}
    with pytest.raises(StoreError, match="different content"):
        pg.commit_candle(expected_last_ts=last, close_ts=last + H, state=state, events=[], orders=[], trades=[],
                         equity=None, decision=None, signal=forged)
    with session_scope(engine) as s:
        assert s.scalar(select(TradingSignal.content_hash).where(
            TradingSignal.signal_id == stored.signal_id)) == stored.content_hash


def test_stale_writer_is_refused(engine):
    df, rows, sigs = _data()
    pg, trader = pg_setup(engine)
    trader.process(rows[:10], sigs)
    last, state = pg.load_state()
    with pytest.raises(StoreError, match="state moved on"):
        pg.commit_candle(expected_last_ts=last - H, close_ts=last + H, state=state, events=[], orders=[],
                         trades=[], equity=None, decision=None)


def test_single_writer_advisory_lock(engine):
    pg, _ = pg_setup(engine)
    with pg.exclusive():
        with pytest.raises(StoreLocked):
            with PostgresPaperStore(engine, "acct").exclusive():
                pass
        with PostgresPaperStore(engine, "other").exclusive():      # other accounts are independent
            pass
    with pg.exclusive():                                            # released afterwards
        pass
    assert lock_key("acct") == lock_key("acct") != lock_key("other")


def test_existing_account_is_never_overwritten_and_missing_account_is_an_error(engine):
    pg, _ = pg_setup(engine)
    with pytest.raises(StoreError, match="already exists"):
        PaperTrader.create(pg, start_after_close_ts=T0)
    with pytest.raises(StoreError, match="no paper account"):
        PostgresPaperStore(engine, "nobody").load_state()


def test_kill_switch_commands_are_persisted(engine):
    pg, trader = pg_setup(engine, enable=False)
    assert pg.load_state()[1]["kill_switch"]["state"] == "DISABLED"
    assert trader.command("enable", by="op", reason="start", now_ms=T0 + 1)["state"] == "ENABLED"
    assert trader.command("kill", by="op", reason="incident", now_ms=T0 + 2)["state"] == "HALTED"
    assert PaperTrader(PostgresPaperStore(engine, "acct")).simulation()[1].risk.kill_switch.state == "HALTED"


def test_kill_switch_disabled_blocks_orders_in_postgres_too(engine):
    df, rows, sigs = _data()
    pg, trader = pg_setup(engine, enable=False)
    trader.process(rows[:120], sigs)
    assert pg.count("orders") == 0
    assert "kill_switch_disabled" in pg.latest_event("risk_decision")["reasons"]


def test_paper_cli_store_option(engine, monkeypatch, capsys):
    from app.paper.__main__ import main
    monkeypatch.setattr("app.db.session.get_engine", lambda *a, **k: engine)
    pg_setup(engine, name="cli")
    assert main(["status", "--name", "cli", "--store", "postgres"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["account"]["store"] == "postgres" and out["account"]["real_orders"] is False
    assert main(["events", "--name", "cli", "--store", "postgres", "--tail", "2"]) == 0
    assert main(["status", "--name", "nobody", "--store", "postgres"]) == 1
