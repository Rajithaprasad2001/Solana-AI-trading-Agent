"""Centralized market data service (Phase 3).

Public API:
    MarketDataService   - backfill / incremental update / read closed candles
    ParquetCandleStore  - on-disk cache (one Parquet file per exchange/symbol/timeframe)
    CcxtExchangeSource  - exchange adapter (public endpoints only, retries)
    validate_candles    - strict candle validation
    DataSnapshot        - fixed, fingerprinted dataset boundary (Phase 7)
"""

from app.data.exchange import CcxtExchangeSource, MarketDataUnavailable, RetryPolicy
from app.data.service import MarketDataService, UpdateResult, build_default_service
from app.data.snapshot import DataSnapshot, SnapshotMarketData, create_snapshot, load_snapshot, parse_utc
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
    "DataSnapshot",
    "DataValidationError",
    "Gap",
    "MarketDataService",
    "MarketDataUnavailable",
    "ParquetCandleStore",
    "RetryPolicy",
    "SUPPORTED_TIMEFRAMES",
    "SnapshotMarketData",
    "UpdateResult",
    "ValidationReport",
    "build_default_service",
    "create_snapshot",
    "find_gaps",
    "load_snapshot",
    "parse_utc",
    "timeframe_to_ms",
    "validate_candles",
]
