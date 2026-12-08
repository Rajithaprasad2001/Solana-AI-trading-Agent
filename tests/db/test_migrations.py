"""Alembic: fresh upgrade, downgrade, re-upgrade; models == migrations; downgrade touches only its own tables."""

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text

from app.db.models import Base
from tests.db.conftest import downgrade, engine_for, upgrade

pytestmark = pytest.mark.postgres

TABLES = {"market_candles", "trading_signals", "paper_accounts", "paper_state", "paper_events", "paper_decisions",
          "paper_orders", "paper_fills", "paper_trades", "portfolio_snapshots", "backtest_runs", "system_events"}


def _tables(engine):
    return set(inspect(engine).get_table_names())


def test_database_connection_and_utc(fresh_url):
    engine = engine_for(fresh_url)
    with engine.connect() as con:
        assert con.execute(text("SELECT 1")).scalar() == 1
        assert con.execute(text("SHOW TIME ZONE")).scalar() == "UTC"
        assert con.execute(text("SELECT current_database()")).scalar().startswith("qp_test_")
    engine.dispose()


def test_upgrade_downgrade_upgrade_on_a_fresh_database(fresh_url):
    engine = engine_for(fresh_url)
    assert _tables(engine) == set()
    upgrade(engine)
    assert TABLES | {"alembic_version"} == _tables(engine)
    with engine.connect() as con:
        assert con.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0001"
    downgrade(engine, "base")
    assert _tables(engine) == {"alembic_version"}
    with engine.connect() as con:
        assert con.execute(text("SELECT count(*) FROM alembic_version")).scalar() == 0
    upgrade(engine)                                   # reproducible
    assert TABLES <= _tables(engine)
    engine.dispose()


def test_models_and_migrations_do_not_diverge(fresh_url):
    engine = engine_for(fresh_url)
    upgrade(engine)
    with engine.connect() as con:
        diff = compare_metadata(MigrationContext.configure(con, opts={"compare_type": True}), Base.metadata)
    assert diff == []
    engine.dispose()


def test_downgrade_never_touches_other_tables(fresh_url):
    engine = engine_for(fresh_url)
    with engine.begin() as con:
        con.execute(text("CREATE TABLE project_data (id int PRIMARY KEY, v text)"))
        con.execute(text("INSERT INTO project_data VALUES (1, 'keep me')"))
    upgrade(engine)
    downgrade(engine, "base")
    with engine.connect() as con:
        assert con.execute(text("SELECT v FROM project_data")).scalar() == "keep me"
    engine.dispose()


def test_cli_refuses_downgrade_without_confirmation(capsys):
    from app.db.__main__ import main
    assert main(["downgrade", "base"]) == 2
    assert "refused" in capsys.readouterr().err
