"""FastAPI application: read-only /api/v1 over PostgreSQL.

    uvicorn app.api.main:app            (docker compose up -d api  ->  http://127.0.0.1:8000/docs)

Safety: GET routes only, READ ONLY database transactions, no exchange client, no order submission.
"""

from __future__ import annotations

import re
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import Engine
from starlette.middleware.base import BaseHTTPMiddleware

from app.api import errors
from app.api.routers import backtests, health, market_data, paper_trading, portfolio, signals
from app.api.settings import API_PREFIX, API_VERSION, ApiSettings
from app.config import get_settings
from app.core.logging import configure_logging, get_logger

log = get_logger("app.api")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")

SECURITY_HEADERS = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
                    "Cache-Control": "no-store"}

DESCRIPTION = """Read-only research API for the SOL/USDT quantitative research and **paper-trading** platform.

* Market data, signal-engine outputs, simulated paper orders, fills and portfolio snapshots, backtest runs.
* **No endpoint places, changes or sends orders.** Paper trading is a simulation; nothing reaches an exchange.
* Decimal values are JSON strings (exact). Times are UTC (ISO 8601).
* Backtest results are research records, not a claim of profitability.
"""


class RequestContext(BaseHTTPMiddleware):
    """Request id, access log (no query strings, no bodies), security headers, last-resort 500."""

    async def dispatch(self, request: Request, call_next):
        rid = request.headers.get("x-request-id", "")
        rid = rid if _REQUEST_ID.match(rid) else uuid.uuid4().hex
        request.state.request_id = rid
        t0 = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception as exc:  # noqa: BLE001 - never expose a stack trace to the client
            log.exception("api_unhandled_error", extra={"request_id": rid, "path": request.url.path,
                                                        "error": type(exc).__name__})
            response = errors.error_response(request, 500, "internal_error", "internal error")
        response.headers["X-Request-ID"] = rid
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        log.info("api_request", extra={"request_id": rid, "method": request.method, "path": request.url.path,
                                       "status": response.status_code,
                                       "ms": round(1000 * (time.perf_counter() - t0), 1)})
        return response


def create_app(engine: Engine | None = None, settings: ApiSettings | None = None) -> FastAPI:
    configure_logging()
    get_settings()                                   # refuses LIVE_TRADING_ENABLED=true
    settings = settings or ApiSettings()
    app = FastAPI(title="Quant research platform API (read-only)", version=API_VERSION, description=DESCRIPTION,
                  docs_url="/docs" if settings.docs_enabled else None,
                  redoc_url="/redoc" if settings.docs_enabled else None,
                  openapi_url="/openapi.json" if settings.docs_enabled else None)
    app.state.settings = settings
    app.state.engine = engine
    errors.install(app)
    app.add_middleware(RequestContext)
    if settings.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=list(settings.cors_origins), allow_methods=["GET"],
                           allow_headers=["Accept", "Content-Type", "X-Request-ID"], allow_credentials=False,
                           expose_headers=["X-Request-ID"], max_age=600)
    for r in (health.router, market_data.router, signals.router, portfolio.router, backtests.router,
              paper_trading.router):
        app.include_router(r, prefix=API_PREFIX)
    return app


app = create_app()
