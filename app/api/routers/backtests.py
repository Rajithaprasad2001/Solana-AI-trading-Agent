from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Path, Query

from app.api.dependencies import DB, Paging
from app.api.schemas.common import ERRORS, NOT_FOUND, PageOf, page_info
from app.api.schemas.models import BacktestDetail, BacktestSummary
from app.api.services import queries as q

router = APIRouter(prefix="/backtests", tags=["backtests"])
NAME = r"^[A-Za-z0-9_.-]{1,64}$"


@router.get("", response_model=PageOf[BacktestSummary], responses=ERRORS, summary="Recorded backtest runs")
def list_backtests(db: DB, page: Paging,
                   strategy: Annotated[str | None, Query(pattern=NAME)] = None,
                   mode: Literal["spot", "futures"] | None = None,
                   period: Annotated[str | None, Query(pattern=NAME)] = None,
                   variant: Annotated[str | None, Query(pattern=NAME)] = None,
                   status: Literal["completed", "failed"] | None = None,
                   protocol_hash: Annotated[str | None, Query(pattern=r"^[0-9a-f]{64}$")] = None):
    items, total = q.backtests(db, strategy=strategy, mode=mode, period=period, variant=variant, status=status,
                               protocol_hash=protocol_hash, page=page)
    return PageOf[BacktestSummary](items=[BacktestSummary.model_validate(i) for i in items],
                                   page=page_info(page.limit, page.offset, total))


@router.get("/{run_id}", response_model=BacktestDetail, responses=NOT_FOUND,
            summary="One backtest run with metrics and details")
def get_backtest(db: DB, run_id: Annotated[str, Path(pattern=r"^[A-Za-z0-9-]{1,64}$")]):
    return BacktestDetail.model_validate(q.backtest(db, run_id))
