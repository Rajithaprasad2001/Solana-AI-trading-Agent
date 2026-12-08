from __future__ import annotations

from functools import lru_cache
from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import Engine

from app.api.dependencies import engine_dep
from app.api.schemas.common import ErrorResponse
from app.api.schemas.models import DatabaseHealth, Health
from app.api.settings import API_VERSION
from app.db.session import ping
from app.db.timeutil import utcnow

router = APIRouter(tags=["health"])


@lru_cache(maxsize=1)
def expected_revision() -> str | None:
    from alembic.script import ScriptDirectory

    from app.db.__main__ import alembic_config
    return ScriptDirectory.from_config(alembic_config()).get_current_head()


@router.get("/health", response_model=Health, summary="Liveness (no database access)")
def health() -> Health:
    return Health(status="ok", service="quant-platform-api", version=API_VERSION, time=utcnow(), read_only=True,
                  real_orders=False)


@router.get("/health/db", response_model=DatabaseHealth, summary="Database connectivity and migration revision",
            responses={503: {"model": ErrorResponse}})
def health_db(engine: Annotated[Engine, Depends(engine_dep)]):
    st = ping(engine)
    head = expected_revision()
    if not st["ok"]:
        return JSONResponse({"status": "unavailable", "database": "unreachable", "revision": None,
                             "expected_revision": head}, status_code=503)
    ok = st["revision"] == head
    body = DatabaseHealth(status="ok" if ok else "degraded", database="reachable", revision=st["revision"],
                          expected_revision=head)
    return body if ok else JSONResponse(body.model_dump(), status_code=503)
