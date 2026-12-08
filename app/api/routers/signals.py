from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Path, Query

from app.api.dependencies import DB, ID_PATTERN, TIMEFRAME_PATTERN, Paging, Range
from app.api.schemas.common import ERRORS, NOT_FOUND, PageOf, page_info
from app.api.schemas.models import SignalDetail, SignalSummary
from app.api.services import queries as q

router = APIRouter(prefix="/signals", tags=["signals"])


@router.get("", response_model=PageOf[SignalSummary], responses=ERRORS, summary="Signal-engine outputs")
def list_signals(db: DB, page: Paging, rng: Range,
                 symbol: Annotated[str | None, Query(pattern=r"^[A-Z0-9]{2,15}/[A-Z0-9]{2,15}$")] = None,
                 timeframe: Annotated[str | None, Query(pattern=TIMEFRAME_PATTERN)] = None,
                 direction: Literal["BUY", "SELL", "HOLD"] | None = None,
                 status: Literal["actionable", "hold"] | None = None,
                 strategy: Annotated[str | None, Query(pattern=r"^[A-Za-z0-9_.-]{1,64}$")] = None):
    items, total = q.signals(db, symbol=symbol, timeframe=timeframe, direction=direction, status=status,
                             strategy=strategy, rng=rng, page=page)
    return PageOf[SignalSummary](items=[SignalSummary.model_validate(i) for i in items],
                                 page=page_info(page.limit, page.offset, total))


@router.get("/{signal_id}", response_model=SignalDetail, responses=NOT_FOUND,
            summary="One signal with its full original evidence")
def get_signal(db: DB, signal_id: Annotated[str, Path(pattern=ID_PATTERN)]):
    return SignalDetail.model_validate(q.signal(db, signal_id))
