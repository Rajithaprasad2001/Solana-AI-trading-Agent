"""Database settings from environment variables. No credential has a default; passwords are never logged."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from sqlalchemy.engine import URL, make_url

ALLOWED_DRIVERS = ("postgresql+psycopg",)


class DatabaseConfigError(RuntimeError):
    """DATABASE_URL is missing or invalid. The message never contains the password."""


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise DatabaseConfigError(f"{name} must be an integer") from None
    if value < 0:
        raise DatabaseConfigError(f"{name} must be >= 0")
    return value


def parse_url(raw: str | None, *, variable: str = "DATABASE_URL") -> URL:
    if not raw or not raw.strip():
        raise DatabaseConfigError(f"{variable} is not set (e.g. postgresql+psycopg://USER:PASSWORD@db:5432/"
                                  "quant_platform); PostgreSQL is opt-in, SQLite stays the paper default")
    try:
        url = make_url(raw.strip())
    except Exception:  # noqa: BLE001 - the parser error may echo the URL (and its password)
        raise DatabaseConfigError(f"{variable} is not a valid database URL") from None
    if url.drivername not in ALLOWED_DRIVERS:
        raise DatabaseConfigError(f"{variable} must use one of {ALLOWED_DRIVERS}, got {url.drivername!r}")
    if not url.database:
        raise DatabaseConfigError(f"{variable} has no database name")
    return url


def masked(url: URL) -> str:
    """The URL with the password hidden: safe for logs and error messages."""
    return url.render_as_string(hide_password=True)


@dataclass(frozen=True)
class DatabaseSettings:
    url: URL = field(repr=False)
    pool_size: int = 5
    max_overflow: int = 5
    pool_timeout_s: int = 10
    pool_recycle_s: int = 1800
    statement_timeout_ms: int = 30_000
    connect_timeout_s: int = 5
    echo: bool = False

    @classmethod
    def from_env(cls, variable: str = "DATABASE_URL") -> DatabaseSettings:
        return cls(url=parse_url(os.environ.get(variable), variable=variable),
                   pool_size=_env_int("DB_POOL_SIZE", 5), max_overflow=_env_int("DB_MAX_OVERFLOW", 5),
                   pool_timeout_s=_env_int("DB_POOL_TIMEOUT", 10), pool_recycle_s=_env_int("DB_POOL_RECYCLE", 1800),
                   statement_timeout_ms=_env_int("DB_STATEMENT_TIMEOUT_MS", 30_000),
                   connect_timeout_s=_env_int("DB_CONNECT_TIMEOUT", 5),
                   echo=os.environ.get("DB_ECHO", "").strip().lower() in {"1", "true", "yes"})

    @property
    def safe_url(self) -> str:
        return masked(self.url)

    def __repr__(self) -> str:  # never print the password
        return f"DatabaseSettings(url={self.safe_url!r}, pool_size={self.pool_size})"


__all__ = ["DatabaseConfigError", "DatabaseSettings", "masked", "parse_url"]
