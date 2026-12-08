"""Engine (connection pool), sessions and transactions.

``session_scope`` is the unit of work: everything inside commits together or rolls back together.
Every connection runs in UTC with a statement timeout. ``read_only=True`` opens a READ ONLY
transaction: PostgreSQL itself then refuses any write (used by the API).
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.core.logging import get_logger
from app.db.config import DatabaseSettings, masked

log = get_logger(__name__)

_lock = threading.Lock()
_engines: dict[str, Engine] = {}


class DatabaseError(RuntimeError):
    """A database operation failed. The message is safe to log (no credentials, no SQL parameters)."""


def make_engine(settings: DatabaseSettings | None = None, *, url: URL | None = None, **overrides) -> Engine:
    settings = settings or DatabaseSettings.from_env()
    url = url or settings.url
    options = f"-c timezone=UTC -c statement_timeout={settings.statement_timeout_ms}"
    kwargs = dict(pool_size=settings.pool_size, max_overflow=settings.max_overflow,
                  pool_timeout=settings.pool_timeout_s, pool_recycle=settings.pool_recycle_s, pool_pre_ping=True,
                  echo=settings.echo, hide_parameters=True,
                  connect_args={"options": options, "connect_timeout": settings.connect_timeout_s,
                                "application_name": "quant-platform"})
    kwargs.update(overrides)
    if kwargs.get("poolclass") is NullPool:                   # one-shot tools (migrations): no pool settings
        for key in ("pool_size", "max_overflow", "pool_timeout", "pool_recycle"):
            kwargs.pop(key, None)
    engine = create_engine(url, **kwargs)

    @event.listens_for(engine, "connect")
    def _utc(dbapi_conn, _record):  # belt and braces: options may be ignored by a pooler
        with dbapi_conn.cursor() as cur:
            cur.execute("SET TIME ZONE 'UTC'")
        dbapi_conn.commit()

    log.info("db_engine_created", extra={"url": masked(url), "pool_size": kwargs.get("pool_size")})
    return engine


def get_engine(settings: DatabaseSettings | None = None) -> Engine:
    """Process-wide engine for DATABASE_URL (one pool per URL)."""
    settings = settings or DatabaseSettings.from_env()
    key = masked(settings.url) + "#" + str(hash(settings.url.password))
    with _lock:
        if key not in _engines:
            _engines[key] = make_engine(settings)
        return _engines[key]


def dispose_all() -> None:
    with _lock:
        for engine in _engines.values():
            engine.dispose()
        _engines.clear()


def session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)


@contextmanager
def session_scope(engine: Engine, *, read_only: bool = False) -> Iterator[Session]:
    """One transaction: commit on success, roll back on any exception (then re-raise)."""
    session = session_factory(engine)()
    try:
        if read_only:
            session.execute(text("SET TRANSACTION READ ONLY"))
        yield session
        if read_only:
            session.rollback()
        else:
            session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


def ping(engine: Engine) -> dict:
    """Connectivity check: server reachable, migration revision."""
    try:
        with engine.connect() as con:
            con.execute(text("SELECT 1"))
            try:
                rev = con.execute(text("SELECT version_num FROM alembic_version")).scalar()
            except SQLAlchemyError:
                rev = None
        return {"ok": True, "revision": rev}
    except SQLAlchemyError as exc:
        log.warning("db_ping_failed", extra={"error": type(exc).__name__})
        return {"ok": False, "error": type(exc).__name__}


__all__ = ["DatabaseError", "dispose_all", "get_engine", "make_engine", "ping", "session_factory", "session_scope"]
