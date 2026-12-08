"""Alembic environment. The URL comes from DATABASE_URL (never from alembic.ini); tests pass a connection."""

from __future__ import annotations

from alembic import context
from sqlalchemy import pool

from app.db.config import DatabaseSettings
from app.db.models import Base
from app.db.session import make_engine

config = context.config
target_metadata = Base.metadata


def _configure(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True,
                      compare_server_default=True, transaction_per_migration=True)


def run_migrations_offline() -> None:
    settings = DatabaseSettings.from_env()
    context.configure(url=settings.url.render_as_string(hide_password=False), target_metadata=target_metadata,
                      literal_binds=True, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        _configure(connection)
        with context.begin_transaction():
            context.run_migrations()
        return
    engine = make_engine(DatabaseSettings.from_env(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        _configure(connection)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
