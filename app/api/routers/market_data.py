from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Path, Query

from app.api.dependencies import DB, SYMBOL_PATTERN, TIMEFRAME_PATTERN, Paging, Range
from app.api.schemas.common import ERRORS, NOT_FOUND, PageOf, page_info
from app.api.schemas.models import Candle, Series
from app.api.services import queries as q

router = APIRouter(prefix="/market-data", tags=["market data"])


@router.get("", response_model=list[Series], responses=ERRORS, summary="Stored candle series")
def list_series(db: DB):
    return q.series(db)


@router.get("/{symbol}", response_model=PageOf[Candle], responses=NOT_FOUND,
            summary="Closed candles of one symbol (e.g. SOLUSDT or SOL-USDT)")
def get_candles(db: DB, page: Paging, rng: Range,
                symbol: Annotated[str, Path(pattern=SYMBOL_PATTERN)],
                timeframe: Annotated[str, Query(pattern=TIMEFRAME_PATTERN)] = "1h",
                order: Annotated[Literal["asc", "desc"], Query()] = "desc"):
    sym = q.resolve_symbol(db, symbol)
    items, total = q.candles(db, sym, timeframe, rng, page, order == "desc")
    return PageOf[Candle](items=[Candle.model_validate(c) for c in items],
                          page=page_info(page.limit, page.offset, total))
