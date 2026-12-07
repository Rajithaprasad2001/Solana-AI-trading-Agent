"""Centralized market data service (Phase 3).

Public API:
    MarketDataService   - backfill / incremental update / read closed candles
    ParquetCandleStore  - on-disk cache (one Parquet file per exchange/symbol/timeframe)
    CcxtExchangeSource  - exchange adapter (public endpoints only, retries)
    validate_candles    - strict candle validation
"""

from app.data.exchange import CcxtExchangeSource, MarketDataUnavailable, RetryPolicy
from app.data.service import MarketDataService, UpdateResult, build_default_service
from app.data.store import ParquetCandleStore
from app.data.timeframes import SUPPORTED_TIMEFRAMES, timeframe_to_ms
from app.data.validation import (
    CANDLE_COLUMNS,
    DataValidationError,
    Gap,
    ValidationReport,
    find_gaps,
    validate_candles,
)

__all__ = [
    "CANDLE_COLUMNS",
    "CcxtExchangeSource",
    "DataValidationError",
    "Gap",
    "MarketDataService",
    "MarketDataUnavailable",
    "ParquetCandleStore",
    "RetryPolicy",
    "SUPPORTED_TIMEFRAMES",
    "UpdateResult",
    "ValidationReport",
    "build_default_service",
    "find_gaps",
    "timeframe_to_ms",
    "validate_candles",
]
