"""Paper trading: persistence, restart recovery, crash rollback, duplicate prevention, kill switch,
monitoring, equivalence with the backtester, and no exchange-order code."""

import ast
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from app.backtest.config import BacktestConfig
from app.backtest.engine import candle_rows
from app.paper.monitor import status
from app.paper.store import PaperStore, StoreError, StoreLocked
from app.paper.trader import PaperTrader
from tests.backtest.helpers import H, T0, flat, frame, run, signal, sim
from tests.backtest.test_simulation import _causal_strategy, _walk

PAPER_DIR = Path(__file__).resolve().parents[2] / "app" / "paper"


def _setup(tmp_path, mode="spot", enable=True, name="acct"):
    store = PaperStore(tmp_path / f"{name}.sqlite")
    trader = PaperTrader.create(store, config=BacktestConfig(mode=mode), start_after_close_ts=T0, strategy="test")
    if enable:
        trader.command("enable", by="tester", reason="paper test", now_ms=T0)
    return store, trader


def _data(n=240, seed=21):
    df = frame(_walk(n, seed))
    return df, candle_rows(df, "1h", None, None), _causal_strategy(df).signals


def test_kill_switch_starts_disabled_and_blocks_orders(tmp_path):
    store, trader = _setup(tmp_path, enable=False)
    df, rows, sigs = _data()
    trader.process(rows[:120], sigs)
    assert store.query("SELECT COUNT(*) FROM orders")[0][0] == 0
    codes = [json.loads(r[0])["reasons"] for r in store.query("SELECT data FROM events WHERE kind='risk_decision'")]
    assert codes and all("kill_switch_disabled" in c for c in codes)


def test_paper_equals_backtest_and_survives_restarts(tmp_path):
    df, rows, sigs = _data()
    # reference: one uninterrupted simulation
    ref = sim()
    run(ref, rows, sigs)
    # paper: several "processes", each a fresh PaperTrader on the same file
    store, _ = _setup(tmp_path)
    for chunk in (rows[:50], rows[50:51], rows[51:170], rows[170:]):
        PaperTrader(store).process(chunk, sigs)
    _, state = store.load_state()
    assert state["account"] == ref.to_state()["account"]
    stored = sorted(json.loads(r[0])["position_id"] for r in store.query("SELECT data FROM trades"))
    assert stored == sorted(t["position_id"] for t in ref.closed_trades) and stored
    assert store.query("SELECT COUNT(*) FROM equity")[0][0] == len(rows)


def test_reprocessing_the_same_candles_is_a_no_op(tmp_path):
    store, trader = _setup(tmp_path)
    df, rows, sigs = _data()
    trader.process(rows[:100], sigs)
    before = store.query("SELECT COUNT(*) FROM events")[0][0], store.load_state()
    out = PaperTrader(store).process(rows[:100], sigs)                 # e.g. a restart re-reading the cache
    assert out["processed"] == 0 and out["skipped"] == 100
    assert (store.query("SELECT COUNT(*) FROM events")[0][0], store.load_state()) == before


@pytest.mark.parametrize("where", ["events", "orders"])
def test_crash_mid_candle_rolls_back_and_replays_identically(tmp_path, where):
    df, rows, sigs = _data()
    clean_store, clean = _setup(tmp_path, name="clean")
    clean.process(rows, sigs)
    store, trader = _setup(tmp_path, name="crashy")
    # find a candle that submits an order, crash while committing it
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
    with pytest.raises(RuntimeError, match="simulated crash"):
        PaperTrader(store).process([target], sigs, crash=where)
    last, _ = store.load_state()
    assert last == rows[upto - 1].close_ts                             # nothing of the crashed candle was kept
    PaperTrader(store).process(rows, sigs)                             # restart: continues from the last commit
    assert store.load_state()[1]["account"] == clean_store.load_state()[1]["account"]
    ids = [r[0] for r in store.query("SELECT order_id FROM orders")]
    assert len(ids) == len(set(ids)) == clean_store.query("SELECT COUNT(*) FROM orders")[0][0]


def test_duplicate_order_rows_are_refused_by_the_database(tmp_path):
    store, trader = _setup(tmp_path)
    df, rows, sigs = _data()
    trader.process(rows, sigs)
    oid = store.query("SELECT order_id FROM orders LIMIT 1")[0][0]
    last, state = store.load_state()
    with pytest.raises(Exception):
        store.commit_candle(expected_last_ts=last, close_ts=last + H, state=state, events=[],
                            orders=[{"order_id": oid, "order_kind": "entry", "ts": last}], trades=[], equity=None,
                            decision=None)
    assert store.load_state()[0] == last


def test_stale_writer_is_refused(tmp_path):
    store, trader = _setup(tmp_path)
    df, rows, sigs = _data()
    trader.process(rows[:10], sigs)
    last, state = store.load_state()
    with pytest.raises(StoreError):
        store.commit_candle(expected_last_ts=last - H, close_ts=last + H, state=state, events=[], orders=[],
                            trades=[], equity=None, decision=None)


def test_single_writer_lock(tmp_path):
    store, trader = _setup(tmp_path)
    with store.exclusive():
        with pytest.raises(StoreLocked):
            with PaperStore(store.path).exclusive():
                pass


def test_existing_account_is_never_overwritten(tmp_path):
    store, _ = _setup(tmp_path)
    with pytest.raises(StoreError):
        PaperTrader.create(store, start_after_close_ts=T0)


def test_kill_and_resume_are_persisted(tmp_path):
    store, trader = _setup(tmp_path)
    assert trader.command("kill", by="op", reason="incident", now_ms=T0 + 1)["state"] == "HALTED"
    assert PaperTrader(store).simulation()[1].risk.kill_switch.state == "HALTED"
    assert trader.command("resume", by="op", reason="reviewed", now_ms=T0 + 2)["state"] == "ENABLED"
    _, state = store.load_state()
    assert state["kill_switch"]["mode"] == "paper"


def test_futures_paper_account_and_status(tmp_path):
    store, trader = _setup(tmp_path, mode="futures")
    df, rows, sigs = _data()
    trader.process(rows, sigs)
    st = status(store, now_ms=rows[-1].close_ts)
    json.dumps(st, default=str)
    for key in ("account", "market", "current_signal", "last_risk_decision", "open_positions", "daily_performance",
                "recent_trades", "risk", "health"):
        assert key in st
    assert st["account"]["mode"] == "futures" and st["account"]["real_orders"] is False
    assert st["daily_performance"] and st["recent_trades"]


def test_step_uses_only_closed_candles_and_records_health(tmp_path):
    store, trader = _setup(tmp_path)
    df, rows, sigs = _data(60)

    class Src:
        name = "fake"

        def now_ms(self):
            return T0 + 30 * H + 5 * 60_000                            # candle 30 is still open

    class Data:
        source = Src()

        def update(self, *a):
            return None

        def get_candles(self, symbol, tf, start_ms=None):
            return df[df["timestamp"] >= start_ms] if start_ms else df

    class Provider:
        timeframes = ["1h"]

        def decisions(self, ts):
            return {t: sigs.get(t) for t in ts}

    out = trader.step(Data(), Provider())
    assert out["processed"] == 30 and out["last_close_ts"] == T0 + 30 * H
    assert store.health()["stale"] is False


def test_paper_code_has_no_exchange_order_path():
    for path in PAPER_DIR.glob("*.py"):
        src = path.read_text()
        tree = ast.parse(src)
        mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module} | \
               {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        assert "ccxt" not in mods, path.name
        for word in ("create_order", "withdraw", "apiKey", "api_key", "secret", "private"):
            assert word not in src, (path.name, word)
    for path in (PAPER_DIR.parent / "backtest").glob("*.py"):
        src = path.read_text()
        assert "ccxt" not in src and "create_order" not in src, path.name
