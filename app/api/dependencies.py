"""Dependency injection: database session (READ ONLY transaction), pagination, time ranges."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Iterator

from fastapi import Depends, Query, Request
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.api.errors import ApiError
from app.db.session import get_engine, session_scope


def engine_dep(request: Request) -> Engine:
    engine = getattr(request.app.state, "engine", None)
    if engine is None:
        engine = get_engine()                     # DATABASE_URL; DatabaseConfigError -> 503
        request.app.state.engine = engine
    return engine


def db_session(engine: Annotated[Engine, Depends(engine_dep)]) -> Iterator[Session]:
    """One READ ONLY transaction per request: PostgreSQL refuses any write made through it."""
    with session_scope(engine, read_only=True) as session:
        yield session


DB = Annotated[Session, Depends(db_session)]


@dataclass(frozen=True)
class Page:
    limit: int
    offset: int


def page_params(request: Request,
                limit: Annotated[int | None, Query(ge=1, description="page size (max 500)")] = None,
                offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0) -> Page:
    settings = request.app.state.settings
    limit = settings.default_page_size if limit is None else limit
    if limit > settings.max_page_size:
        raise ApiError(422, "validation_error", f"limit must be <= {settings.max_page_size}")
    return Page(limit=limit, offset=offset)


Paging = Annotated[Page, Depends(page_params)]


@dataclass(frozen=True)
class TimeRange:
    start: datetime | None
    end: datetime | None


def time_range(start: Annotated[datetime | None, Query(description="inclusive, ISO 8601 with timezone")] = None,
               end: Annotated[datetime | None, Query(description="exclusive, ISO 8601 with timezone")] = None
               ) -> TimeRange:
    for name, value in (("start", start), ("end", end)):
        if value is not None and value.tzinfo is None:
            raise ApiError(422, "validation_error", f"{name} must include a timezone (e.g. 2026-01-01T00:00:00Z)")
    if start is not None and end is not None and start >= end:
        raise ApiError(422, "invalid_range", "start must be before end")
    return TimeRange(start, end)


Range = Annotated[TimeRange, Depends(time_range)]

ACCOUNT_PATTERN = r"^[A-Za-z0-9_.-]{1,64}$"
SYMBOL_PATTERN = r"^[A-Za-z0-9]{2,15}([-_/][A-Za-z0-9]{2,15})?$"
TIMEFRAME_PATTERN = r"^[0-9]{1,3}[mhdwM]$"
ID_PATTERN = r"^[A-Za-z0-9:._/-]{1,240}$"

__all__ = ["DB", "ACCOUNT_PATTERN", "ID_PATTERN", "Page", "Paging", "Range", "SYMBOL_PATTERN",
           "TIMEFRAME_PATTERN", "TimeRange", "db_session", "engine_dep"]
