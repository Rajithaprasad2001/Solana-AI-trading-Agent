"""Shared response shapes. Decimal values are serialized as JSON strings (exact, no float rounding)."""

from __future__ import annotations

from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict

T = TypeVar("T")


class Schema(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class PageInfo(Schema):
    limit: int
    offset: int
    total: int
    next_offset: int | None


class PageOf(Schema, Generic[T]):
    items: list[T]
    page: PageInfo


class ErrorBody(Schema):
    code: str
    message: str
    request_id: str | None = None
    details: list | None = None


class ErrorResponse(Schema):
    error: ErrorBody


ERRORS = {422: {"model": ErrorResponse, "description": "invalid request"},
          503: {"model": ErrorResponse, "description": "database unavailable"},
          500: {"model": ErrorResponse, "description": "internal error (no details exposed)"}}
NOT_FOUND = {404: {"model": ErrorResponse, "description": "not found"}, **ERRORS}


def page_info(limit: int, offset: int, total: int) -> PageInfo:
    nxt = offset + limit
    return PageInfo(limit=limit, offset=offset, total=total, next_offset=nxt if nxt < total else None)


__all__ = ["ERRORS", "ErrorResponse", "NOT_FOUND", "PageInfo", "PageOf", "Schema", "page_info"]
