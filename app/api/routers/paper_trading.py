"""Simulated (paper) orders and fills. Read-only: nothing here creates, changes or sends an order."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Query

from app.api.dependencies import ACCOUNT_PATTERN, DB, ID_PATTERN, Paging, Range
from app.api.schemas.common import NOT_FOUND, PageOf, page_info
from app.api.schemas.models import Fill, Order
from app.api.services import queries as q

router = APIRouter(prefix="/paper", tags=["paper trading (simulated)"])


@router.get("/orders", response_model=PageOf[Order], responses=NOT_FOUND, summary="Simulated paper orders")
def list_orders(db: DB, page: Paging, rng: Range,
                account: Annotated[str | None, Query(pattern=ACCOUNT_PATTERN)] = None,
                status: Literal["submitted", "filled", "partially_filled", "rejected", "cancelled"] | None = None,
                kind: Literal["entry", "exit"] | None = None,
                signal_id: Annotated[str | None, Query(pattern=ID_PATTERN)] = None):
    items, total = q.orders(db, account_name=account, status=status, kind=kind, signal_id=signal_id, rng=rng,
                            page=page)
    return PageOf[Order](items=[Order.model_validate(i) for i in items], page=page_info(page.limit, page.offset, total))


@router.get("/fills", response_model=PageOf[Fill], responses=NOT_FOUND, summary="Simulated paper fills")
def list_fills(db: DB, page: Paging, rng: Range,
               account: Annotated[str | None, Query(pattern=ACCOUNT_PATTERN)] = None,
               order_id: Annotated[str | None, Query(pattern=ID_PATTERN)] = None,
               position_id: Annotated[str | None, Query(pattern=ID_PATTERN)] = None,
               reason: Literal["entry", "stop_loss", "take_profit", "liquidation", "time_exit",
                               "opposite_signal", "end_of_data"] | None = None):
    items, total = q.fills(db, account_name=account, order_id=order_id, position_id=position_id, reason=reason,
                           rng=rng, page=page)
    return PageOf[Fill](items=[Fill.model_validate(i) for i in items], page=page_info(page.limit, page.offset, total))
