from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.dependencies import ACCOUNT_PATTERN, DB, Paging, Range
from app.api.schemas.common import NOT_FOUND, PageOf, page_info
from app.api.schemas.models import Portfolio, PortfolioAccount, Snapshot
from app.api.services import queries as q

router = APIRouter(prefix="/portfolio", tags=["portfolio (paper)"])


@router.get("", response_model=Portfolio, responses=NOT_FOUND,
            summary="Paper accounts with their latest portfolio snapshot")
def get_portfolio(db: DB, account: Annotated[str | None, Query(pattern=ACCOUNT_PATTERN)] = None):
    return Portfolio(accounts=[PortfolioAccount.model_validate(a) for a in q.portfolio(db, account)])


@router.get("/history", response_model=PageOf[Snapshot], responses=NOT_FOUND,
            summary="Portfolio snapshots of one paper account (newest first)")
def get_history(db: DB, page: Paging, rng: Range, account: Annotated[str, Query(pattern=ACCOUNT_PATTERN)]):
    items, total = q.history(db, account, rng, page)
    return PageOf[Snapshot](items=[Snapshot.model_validate(i) for i in items],
                            page=page_info(page.limit, page.offset, total))
