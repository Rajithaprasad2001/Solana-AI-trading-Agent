"""PostgreSQL test fixtures: every test database is a TEMPORARY ``qp_test_<random>`` database created on the
server named by TEST_DATABASE_URL (or DATABASE_URL) and dropped afterwards. The configured database itself is
never written to: it is used only to issue CREATE DATABASE / DROP DATABASE for names that start with
``qp_test_`` (guarded).

Run: docker compose up -d db && docker compose run --rm dev pytest -m postgres
"""

from __future__ import annotations

import os
import uuid
from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL

from app.db.config import DatabaseSettings, parse_url
from app.db.models import Base
from app.db.session import make_engine

PREFIX = "qp_test_"


def server_url() -> URL:
    raw = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not raw:
        pytest.fail("postgres tests need TEST_DATABASE_URL or DATABASE_URL (see .env.example)")
    return parse_url(raw)


def _admin(url: URL):
    return create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT", pool_pre_ping=True,
                         hide_parameters=True)


@contextmanager
def temporary_database():
    url = server_url()
    name = f"{PREFIX}{uuid.uuid4().hex[:12]}"
    assert name.startswith(PREFIX) and name.isidentifier()
    admin = _admin(url)
    try:
        with admin.connect() as con:
            con.execute(text(f'CREATE DATABASE "{name}"'))
    except Exception as exc:  # noqa: BLE001
        admin.dispose()
        pytest.fail(f"cannot create a temporary test database ({type(exc).__name__}); is `docker compose up -d db` "
                    "running?")
    try:
        yield url.set(database=name)
    finally:
        assert name.startswith(PREFIX)
        with admin.connect() as con:
            con.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


def engine_for(url: URL):
    return make_engine(DatabaseSettings(url=url, pool_size=4, max_overflow=4, statement_timeout_ms=60_000))


def upgrade(engine, revision: str = "head") -> None:
    from alembic import command

    from app.db.__main__ import alembic_config
    with engine.begin() as con:
        command.upgrade(alembic_config(con), revision)


def downgrade(engine, revision: str) -> None:
    from alembic import command

    from app.db.__main__ import alembic_config
    with engine.begin() as con:
        command.downgrade(alembic_config(con), revision)


@pytest.fixture(scope="session")
def pg_url():
    with temporary_database() as url:
        yield url


@pytest.fixture(scope="session")
def pg_engine(pg_url):
    engine = engine_for(pg_url)
    upgrade(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def engine(pg_engine):
    """The migrated session database, emptied before each test (only qp_test_* databases are ever truncated)."""
    with pg_engine.begin() as con:
        db = con.execute(text("SELECT current_database()")).scalar()
        assert db.startswith(PREFIX), db
        tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
        con.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    return pg_engine


@pytest.fixture
def fresh_url():
    """An empty database (no migrations) for migration tests."""
    with temporary_database() as url:
        yield url
