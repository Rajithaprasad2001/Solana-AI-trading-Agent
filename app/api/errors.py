"""Central error handling: one JSON shape, no stack traces or SQL in responses.

    {"error": {"code": "...", "message": "...", "request_id": "...", "details": [...]?}}
"""

from __future__ import annotations

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError, OperationalError, SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import get_logger
from app.db.config import DatabaseConfigError

log = get_logger("app.api")

STATUS_CODES = {400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
                405: "method_not_allowed", 406: "not_acceptable", 409: "conflict", 422: "validation_error",
                429: "too_many_requests", 500: "internal_error", 503: "service_unavailable"}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: list | None = None) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details


def request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def error_response(request: Request, status: int, code: str, message: str, details: list | None = None,
                   headers: dict | None = None) -> JSONResponse:
    body = {"code": code, "message": message, "request_id": request_id(request)}
    if details:
        body["details"] = details
    return JSONResponse({"error": body}, status_code=status, headers=headers)


async def api_error(request: Request, exc: ApiError):
    return error_response(request, exc.status, exc.code, exc.message, exc.details)


async def http_error(request: Request, exc: StarletteHTTPException):
    code = STATUS_CODES.get(exc.status_code, "error")
    message = exc.detail if isinstance(exc.detail, str) else code.replace("_", " ")
    return error_response(request, exc.status_code, code, message, headers=getattr(exc, "headers", None))


async def validation_error(request: Request, exc: RequestValidationError):
    # loc / msg / type only: the rejected input value is not echoed back
    details = [{"loc": [str(p) for p in e.get("loc", ())], "msg": e.get("msg"), "type": e.get("type")}
               for e in exc.errors()][:20]
    return error_response(request, 422, "validation_error", "invalid request parameters", details)


async def database_error(request: Request, exc: SQLAlchemyError):
    unavailable = isinstance(exc, (OperationalError, DatabaseConfigError)) or (
        isinstance(exc, DBAPIError) and exc.connection_invalidated)
    log.error("api_database_error", extra={"request_id": request_id(request), "error": type(exc).__name__,
                                           "path": request.url.path})
    if unavailable:
        return error_response(request, 503, "database_unavailable", "the database is unavailable; retry later")
    return error_response(request, 500, "internal_error", "internal error")


async def config_error(request: Request, exc: DatabaseConfigError):
    log.error("api_database_not_configured", extra={"request_id": request_id(request)})
    return error_response(request, 503, "database_not_configured", "the database is not configured")


def install(app) -> None:
    app.add_exception_handler(ApiError, api_error)
    app.add_exception_handler(StarletteHTTPException, http_error)
    app.add_exception_handler(RequestValidationError, validation_error)
    app.add_exception_handler(SQLAlchemyError, database_error)
    app.add_exception_handler(DatabaseConfigError, config_error)


__all__ = ["ApiError", "error_response", "install"]
