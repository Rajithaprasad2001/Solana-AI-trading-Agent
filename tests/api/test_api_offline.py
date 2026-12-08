"""API and database checks that need no database: read-only surface, safe errors, configuration hygiene,
and the isolation of the simulation core from the database layer."""

import ast
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.db.config import DatabaseConfigError, DatabaseSettings, parse_url
from app.db.timeutil import dt_to_ms, ms_to_dt

ROOT = Path(__file__).resolve().parents[2]
SECRET = "s3cr3t-Pa55word"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("API_CORS_ORIGINS", "http://localhost:5173")
    return TestClient(create_app(), raise_server_exceptions=False)


def test_health_needs_no_database(client):
    r = client.get("/api/v1/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok" and body["read_only"] is True and body["real_orders"] is False
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-request-id"]


def test_every_route_is_read_only(client):
    spec = client.get("/openapi.json").json()
    methods = {m for ops in spec["paths"].values() for m in ops}
    assert methods == {"get"}
    expected = {"/api/v1/health", "/api/v1/health/db", "/api/v1/market-data", "/api/v1/market-data/{symbol}",
                "/api/v1/signals", "/api/v1/signals/{signal_id}", "/api/v1/portfolio", "/api/v1/portfolio/history",
                "/api/v1/backtests", "/api/v1/backtests/{run_id}", "/api/v1/paper/orders", "/api/v1/paper/fills"}
    assert set(spec["paths"]) == expected
    for verb in ("post", "put", "patch", "delete"):
        r = getattr(client, verb)("/api/v1/paper/orders")
        assert r.status_code == 405 and r.json()["error"]["code"] == "method_not_allowed"


def test_missing_database_configuration_is_a_safe_503(client):
    r = client.get("/api/v1/signals")
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "database_not_configured" and "Traceback" not in r.text


def test_unreachable_database_is_a_safe_503_without_credentials(monkeypatch):
    from app.db.session import make_engine
    url = parse_url(f"postgresql+psycopg://quant:{SECRET}@127.0.0.1:1/quant_platform")
    engine = make_engine(DatabaseSettings(url=url, connect_timeout_s=1), pool_size=1, max_overflow=0)
    c = TestClient(create_app(engine=engine), raise_server_exceptions=False)
    for path in ("/api/v1/backtests", "/api/v1/health/db"):
        r = c.get(path)
        assert r.status_code == 503 and SECRET not in r.text and "Traceback" not in r.text


def test_cors_allows_only_configured_origins_and_get(client):
    ok = client.options("/api/v1/health", headers={"Origin": "http://localhost:5173",
                                                   "Access-Control-Request-Method": "GET"})
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:5173"
    bad = client.get("/api/v1/health", headers={"Origin": "http://evil.example"})
    assert "access-control-allow-origin" not in bad.headers
    post = client.options("/api/v1/health", headers={"Origin": "http://localhost:5173",
                                                     "Access-Control-Request-Method": "POST"})
    assert post.status_code == 400


def test_wildcard_cors_is_refused(monkeypatch):
    monkeypatch.setenv("API_CORS_ORIGINS", "*")
    with pytest.raises(RuntimeError):
        create_app()


def test_live_trading_flag_cannot_start_the_api(monkeypatch):
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "true")
    with pytest.raises(RuntimeError):
        create_app()


def test_database_url_is_validated_and_never_printed(monkeypatch):
    with pytest.raises(DatabaseConfigError):
        parse_url(None)
    with pytest.raises(DatabaseConfigError, match="must use"):
        parse_url(f"sqlite:///x.db")
    with pytest.raises(DatabaseConfigError) as exc:
        parse_url(f"postgresql+psycopg://u:{SECRET}@h:notaport/db")
    assert SECRET not in str(exc.value)
    monkeypatch.setenv("DATABASE_URL", f"postgresql+psycopg://quant:{SECRET}@db:5432/quant_platform")
    settings = DatabaseSettings.from_env()
    assert SECRET not in repr(settings) and SECRET not in settings.safe_url and "***" in settings.safe_url


def test_epoch_milliseconds_round_trip_exactly():
    for ms in (0, 1, 1672531200000, 1796666400123):
        assert dt_to_ms(ms_to_dt(ms)) == ms
    with pytest.raises(TypeError):
        ms_to_dt(1.5)


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text())
    return {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module} | \
           {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}


def test_simulation_core_has_no_database_dependency():
    for pkg in ("backtest", "risk", "signals", "features", "smc", "ml", "data"):
        for path in (ROOT / "app" / pkg).rglob("*.py"):
            mods = _imports(path)
            bad = {m for m in mods if m.split(".")[0] in ("sqlalchemy", "alembic", "psycopg", "fastapi")
                   or m.startswith("app.db") or m.startswith("app.api")}
            assert not bad, (path, bad)


def test_api_and_db_have_no_exchange_or_order_path():
    for pkg in ("api", "db"):
        for path in (ROOT / "app" / pkg).rglob("*.py"):
            src = path.read_text()
            assert "ccxt" not in _imports(path) and "app.data.exchange" not in _imports(path), path
            for word in ("create_order", "withdraw", "apiKey", "api_key", "BINANCE_API"):
                assert word not in src, (path, word)
            assert "@router.post" not in src and "@router.put" not in src and "@router.delete" not in src


def _service_block(text: str, name: str) -> str:
    lines, out, inside = text.splitlines(), [], False
    for line in lines:
        if line.startswith("  ") and not line.startswith("   ") and line.strip().endswith(":"):
            inside = line.strip() == f"{name}:"
            continue
        if line and not line.startswith(" "):
            inside = False
        if inside:
            out.append(line.split("#", 1)[0].rstrip())
    return "\n".join(out)


def test_compose_keeps_postgres_private():
    text = (ROOT / "compose.yaml").read_text()
    db, api, dev = (_service_block(text, n) for n in ("db", "api", "dev"))
    assert db and api and dev                                  # the existing dev service is kept
    assert "ports:" not in db                                   # PostgreSQL is not published to the host
    ports = [ln.strip() for ln in api.splitlines() if ln.strip().startswith("- \"")]
    assert ports and all(p.startswith('- "127.0.0.1:') for p in ports)
    assert "POSTGRES_PASSWORD: ${POSTGRES_PASSWORD" in db and "pgdata:/var/lib/postgresql/data" in db
    assert "service_healthy" in api and "pg_isready" in db
