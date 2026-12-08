"""API against a temporary PostgreSQL database: data, pagination, filtering, validation, safe errors,
read-only transactions, Decimal exactness."""

import pytest
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.db.importers import import_backtest_results, import_candles
from app.paper.trader import PaperTrader
from tests.backtest.test_paper import _data
from tests.db.test_models import _frame, _results
from tests.db.test_pg_paper import pg_setup

pytestmark = pytest.mark.postgres
V1 = "/api/v1"


@pytest.fixture
def seeded(engine, tmp_path):
    import_candles(engine, _frame(30), symbol="SOL/USDT", timeframe="1h")
    import_backtest_results(engine, _results(tmp_path))
    import_backtest_results(engine, _results(tmp_path, "r2.json", note="second"))
    df, rows, sigs = _data()
    _, trader = pg_setup(engine, name="paper-a")
    trader.process(rows, sigs)
    pg_setup(engine, name="paper-b", mode="futures")
    return TestClient(create_app(engine=engine), raise_server_exceptions=False), rows


def test_health_db(seeded):
    c, _ = seeded
    r = c.get(f"{V1}/health/db")
    assert r.status_code == 200 and r.json() == {"status": "ok", "database": "reachable", "revision": "0001",
                                                 "expected_revision": "0001"}


def test_market_data_series_and_candles_with_pagination(seeded):
    c, _ = seeded
    series = c.get(f"{V1}/market-data").json()
    assert series == [{"symbol": "SOL/USDT", "timeframe": "1h", "candles": 30,
                       "first_open_time": "2026-01-01T00:00:00Z", "last_open_time": "2026-01-02T05:00:00Z"}]
    seen = []
    offset = 0
    while offset is not None:
        body = c.get(f"{V1}/market-data/SOLUSDT", params={"limit": 7, "offset": offset, "order": "asc"}).json()
        assert body["page"]["total"] == 30 and len(body["items"]) <= 7
        seen += [i["open_time"] for i in body["items"]]
        offset = body["page"]["next_offset"]
    assert len(seen) == len(set(seen)) == 30 and seen == sorted(seen)
    first = c.get(f"{V1}/market-data/SOL-USDT", params={"limit": 1, "order": "asc"}).json()["items"][0]
    assert first["open"] == "100.1" and first["volume"] == "1234.567"           # exact decimal strings
    rng = c.get(f"{V1}/market-data/SOL_USDT", params={"start": "2026-01-01T05:00:00Z",
                                                       "end": "2026-01-01T10:00:00+00:00"}).json()
    assert rng["page"]["total"] == 5
    assert c.get(f"{V1}/market-data/SOLUSDT", params={"timeframe": "4h"}).json()["page"]["total"] == 0


def test_signals_list_filter_and_detail(seeded):
    c, _ = seeded
    body = c.get(f"{V1}/signals", params={"limit": 500}).json()
    assert body["page"]["total"] > 0 and "evidence" not in body["items"][0]
    buys = c.get(f"{V1}/signals", params={"direction": "BUY", "limit": 500}).json()
    assert buys["items"] and all(i["direction"] == "BUY" for i in buys["items"])
    times = [i["signal_time"] for i in body["items"]]
    assert times == sorted(times, reverse=True)
    sid = body["items"][0]["signal_id"]
    detail = c.get(f"{V1}/signals/{sid}").json()
    assert detail["signal_id"] == sid and detail["evidence"]["signal_id"] == sid
    assert detail["content_hash"] == detail["evidence"]["content_hash"]
    assert c.get(f"{V1}/signals/sig:does-not-exist").status_code == 404


def test_portfolio_and_history(seeded):
    c, rows = seeded
    accounts = c.get(f"{V1}/portfolio").json()["accounts"]
    assert [a["account"]["name"] for a in accounts] == ["paper-a", "paper-b"]
    a = c.get(f"{V1}/portfolio", params={"account": "paper-a"}).json()["accounts"][0]
    assert a["account"]["real_orders"] is False and a["kill_switch"] == "ENABLED"
    assert a["latest_snapshot"]["equity"] and a["latest_snapshot"]["timestamp"].endswith("Z")
    assert accounts[1]["latest_snapshot"] is None                                  # no candle processed yet
    hist = c.get(f"{V1}/portfolio/history", params={"account": "paper-a", "limit": 10}).json()
    assert hist["page"]["total"] == len(rows) and len(hist["items"]) == 10
    assert c.get(f"{V1}/portfolio/history", params={"account": "missing"}).status_code == 404
    assert c.get(f"{V1}/portfolio/history").status_code == 422                    # account is required


def test_backtests_list_filter_and_detail(seeded):
    c, _ = seeded
    body = c.get(f"{V1}/backtests").json()
    assert body["page"]["total"] == 2
    ids = {i["run_id"] for i in body["items"]}
    assert len(ids) == 2 and {i["result_fingerprint"] for i in body["items"]} == {"f" * 64}
    assert c.get(f"{V1}/backtests", params={"mode": "futures"}).json()["page"]["total"] == 0
    assert c.get(f"{V1}/backtests", params={"protocol_hash": "a" * 64}).json()["page"]["total"] == 2
    detail = c.get(f"{V1}/backtests/{ids.pop()}").json()
    assert detail["net_return"] == "-0.011262" and detail["metrics"]["trades"] == 15
    assert detail["verdict"] == "insufficient_trades"


def test_paper_orders_and_fills(seeded):
    c, _ = seeded
    orders = c.get(f"{V1}/paper/orders", params={"account": "paper-a", "limit": 500}).json()
    assert orders["page"]["total"] > 0 and all(o["simulated"] is True for o in orders["items"])
    filled = c.get(f"{V1}/paper/orders", params={"status": "filled", "kind": "entry", "limit": 500}).json()
    assert filled["items"] and all(o["status"] == "filled" and o["kind"] == "entry" for o in filled["items"])
    fills = c.get(f"{V1}/paper/fills", params={"account": "paper-a", "limit": 500}).json()
    assert fills["page"]["total"] > 0
    oid = filled["items"][0]["order_id"]
    by_order = c.get(f"{V1}/paper/fills", params={"order_id": oid}).json()["items"]
    assert by_order and all(f["order_id"] == oid and f["reason"] == "entry" for f in by_order)
    stops = c.get(f"{V1}/paper/fills", params={"reason": "stop_loss"}).json()["items"]
    assert all(f["order_id"] is None for f in stops)
    assert c.get(f"{V1}/paper/orders", params={"account": "paper-b"}).json()["page"]["total"] == 0


@pytest.mark.parametrize("path,params", [
    ("/market-data/SOLUSDT", {"limit": 0}),
    ("/market-data/SOLUSDT", {"limit": 501}),
    ("/market-data/SOLUSDT", {"offset": -1}),
    ("/market-data/SOLUSDT", {"order": "sideways"}),
    ("/market-data/SOLUSDT", {"start": "not-a-date"}),
    ("/market-data/SOLUSDT", {"start": "2026-01-02T00:00:00Z", "end": "2026-01-01T00:00:00Z"}),
    ("/market-data/SOLUSDT", {"start": "2026-02-03T04:05:06"}),
    ("/market-data/SOL;DROP", {}),
    ("/signals", {"direction": "LONG"}),
    ("/backtests", {"protocol_hash": "xyz"}),
    ("/paper/orders", {"account": "a b"}),
    ("/paper/fills", {"reason": "manual"}),
])
def test_invalid_requests_are_rejected_without_echoing_input(seeded, path, params):
    c, _ = seeded
    r = c.get(V1 + path, params=params)
    assert r.status_code == 422, (path, params, r.text)
    err = r.json()["error"]
    assert err["code"] in ("validation_error", "invalid_range") and err["request_id"]
    for v in params.values():
        if isinstance(v, str) and len(v) > 3:
            assert v not in r.text


def test_unexpected_errors_are_safe_500s(seeded, monkeypatch):
    c, _ = seeded

    def boom(*a, **k):
        raise RuntimeError("password=hunter2 at /app/secret/path.py line 7")

    monkeypatch.setattr("app.api.services.queries.series", boom)
    r = c.get(f"{V1}/market-data", headers={"X-Request-ID": "trace-12345678"})
    assert r.status_code == 500
    assert r.json() == {"error": {"code": "internal_error", "message": "internal error",
                                  "request_id": "trace-12345678"}}
    assert "hunter2" not in r.text and "Traceback" not in r.text


def test_api_transactions_are_read_only(seeded):
    from sqlalchemy import text

    from app.api.dependencies import db_session
    c, _ = seeded
    gen = db_session(c.app.state.engine)
    s = next(gen)
    with pytest.raises(Exception, match="read-only"):
        s.execute(text("INSERT INTO system_events (event_type, severity, message) VALUES ('x', 'info', 'y')"))
    with pytest.raises(Exception):
        next(gen)
