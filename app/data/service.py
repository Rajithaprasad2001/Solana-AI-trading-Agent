"""MarketDataService: the single entry point for candles.

Training, backtesting and live inference all read candles through this
service, so they share one source (Binance), one unit convention
(volume = base asset, e.g. SOL) and one validation policy.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

import ccxt
import pandas as pd

from app.config import Settings, get_settings
from app.core.logging import get_logger
from app.data.exchange import CcxtExchangeSource, OHLCVSource
from app.data.store import ParquetCandleStore, merge_candles
from app.data.timeframes import floor_to_timeframe, timeframe_to_ms
from app.data.validation import (
    Gap,
    add_datetime,
    candles_from_raw,
    empty_candles,
    find_gaps,
    validate_candles,
)

log = get_logger(__name__)

DAY_MS = 86_400_000


def _iso(ms: int | None) -> str | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()


@dataclass
class UpdateResult:
    symbol: str
    timeframe: str
    requests: int = 0
    rows_fetched: int = 0
    rows_added: int = 0
    duplicates_dropped: int = 0
    incomplete_dropped: int = 0
    revised: int = 0
    total_rows: int = 0
    first: str | None = None
    last: str | None = None
    gaps: list[Gap] = field(default_factory=list)

    @property
    def missing_candles(self) -> int:
        return sum(g.missing for g in self.gaps)

    def to_dict(self) -> dict:
        data = asdict(self)
        data["gaps"] = len(self.gaps)
        data["missing_candles"] = self.missing_candles
        return data


class MarketDataService:
    def __init__(
        self,
        source: OHLCVSource,
        store: ParquetCandleStore,
        *,
        default_backfill_days: int = 730,
    ) -> None:
        self.source = source
        self.store = store
        self.default_backfill_days = default_backfill_days

    # ------------------------------------------------------------------ write

    def backfill(self, symbol: str, timeframe: str, days: int | None = None) -> UpdateResult:
        """Ensure the cache covers the last ``days`` days up to the latest closed candle.

        Only ranges not already cached are downloaded.
        """
        days = self.default_backfill_days if days is None else days
        step = timeframe_to_ms(timeframe)
        now = self.source.now_ms()
        start = floor_to_timeframe(now - days * DAY_MS, timeframe)

        meta = self.store.read_metadata(self.source.name, symbol, timeframe)
        ranges: list[tuple[int, int]] = []
        if meta is None:
            ranges.append((start, now))
        else:
            if start < meta["first_timestamp"]:
                ranges.append((start, meta["first_timestamp"]))
            ranges.append((meta["last_timestamp"] + step, now))
        return self._fetch_and_store(symbol, timeframe, ranges, now)

    def update(self, symbol: str, timeframe: str) -> UpdateResult:
        """Incremental update: fetch only candles after the last cached one."""
        meta = self.store.read_metadata(self.source.name, symbol, timeframe)
        if meta is None:
            return self.backfill(symbol, timeframe)
        step = timeframe_to_ms(timeframe)
        now = self.source.now_ms()
        return self._fetch_and_store(
            symbol, timeframe, [(meta["last_timestamp"] + step, now)], now
        )

    # ------------------------------------------------------------------- read

    def get_candles(
        self,
        symbol: str,
        timeframe: str,
        *,
        start_ms: int | None = None,
        end_ms: int | None = None,
        limit: int | None = None,
    ) -> pd.DataFrame:
        """Closed, validated candles from the cache, with a UTC ``datetime`` column."""
        df = self.store.read(self.source.name, symbol, timeframe)
        if start_ms is not None:
            df = df[df["timestamp"] >= start_ms]
        if end_ms is not None:
            df = df[df["timestamp"] < end_ms]
        if limit is not None:
            df = df.tail(limit)
        return add_datetime(df.reset_index(drop=True))

    def get_latest_closed(
        self, symbol: str, timeframe: str, count: int, *, refresh: bool = True
    ) -> pd.DataFrame:
        """Refresh the cache, then return the latest ``count`` closed candles."""
        if refresh:
            self.update(symbol, timeframe)
        return self.get_candles(symbol, timeframe, limit=count)

    def info(self, symbol: str, timeframe: str) -> dict | None:
        return self.store.read_metadata(self.source.name, symbol, timeframe)

    # -------------------------------------------------------------- internals

    def _fetch_range(
        self, symbol: str, timeframe: str, since: int, until: int, result: UpdateResult
    ) -> list[list]:
        step = timeframe_to_ms(timeframe)
        rows: list[list] = []
        cursor = since
        while cursor < until:
            page = self.source.fetch_ohlcv(
                symbol, timeframe, cursor, self.source.max_page_size
            )
            result.requests += 1
            if not page:
                break
            rows.extend(r for r in page if since <= r[0] < until)
            last_ts = int(page[-1][0])
            if last_ts < cursor:  # exchange did not advance; avoid an endless loop
                log.warning("data.pagination_stalled", extra={"symbol": symbol, "cursor": cursor})
                break
            cursor = last_ts + step
        return rows

    def _fetch_and_store(
        self, symbol: str, timeframe: str, ranges: list[tuple[int, int]], now: int
    ) -> UpdateResult:
        result = UpdateResult(symbol=symbol, timeframe=timeframe)

        raw: list[list] = []
        for since, until in ranges:
            if since < until:
                raw.extend(self._fetch_range(symbol, timeframe, since, until, result))
        result.rows_fetched = len(raw)

        fetched, report = validate_candles(
            candles_from_raw(raw), timeframe, symbol=symbol, now_ms=now
        )
        result.duplicates_dropped = report.duplicates_dropped
        result.incomplete_dropped = report.incomplete_dropped

        existing = self.store.read(self.source.name, symbol, timeframe)
        merged, revised = merge_candles(existing, fetched)
        result.revised = len(revised)
        result.rows_added = len(merged) - len(existing)

        if merged.empty:
            log.warning("data.no_candles", extra={"symbol": symbol, "timeframe": timeframe})
            return result

        # Re-validate the merged series: the cache must always be clean.
        merged, full_report = validate_candles(merged, timeframe, symbol=symbol)
        result.gaps = full_report.gaps
        result.total_rows = len(merged)
        first_ts = int(merged["timestamp"].iloc[0])
        last_ts = int(merged["timestamp"].iloc[-1])
        result.first, result.last = _iso(first_ts), _iso(last_ts)

        if result.rows_added or result.revised or not self.store.exists(
            self.source.name, symbol, timeframe
        ):
            largest = max((g.missing for g in result.gaps), default=0)
            self.store.write(
                merged,
                self.source.name,
                symbol,
                timeframe,
                {
                    "symbol": symbol,
                    "timeframe": timeframe,
                    "source": self.source.name,
                    "source_library": f"ccxt {ccxt.__version__}",
                    "timestamp_convention": "candle open time, UTC, epoch ms",
                    "volume_unit": f"base asset ({symbol.split('/')[0]})",
                    "rows": len(merged),
                    "first_timestamp": first_ts,
                    "last_timestamp": last_ts,
                    "first": result.first,
                    "last": result.last,
                    "gap_count": len(result.gaps),
                    "missing_candles": result.missing_candles,
                    "largest_gap_candles": largest,
                    "updated_at": _iso(now),
                },
            )

        log.info("data.updated", extra=result.to_dict())
        return result


def build_default_service(settings: Settings | None = None) -> MarketDataService:
    settings = settings or get_settings()
    return MarketDataService(
        CcxtExchangeSource(settings.exchange_id),
        ParquetCandleStore(settings.data_cache_dir),
        default_backfill_days=settings.backfill_days,
    )


def to_legacy_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Columns expected by legacy live_feed/create_features: Open..Volume, Datetime."""
    if "datetime" not in df.columns:
        df = add_datetime(df)
    return pd.DataFrame(
        {
            "Open": df["open"].to_numpy(),
            "High": df["high"].to_numpy(),
            "Low": df["low"].to_numpy(),
            "Close": df["close"].to_numpy(),
            "Volume": df["volume"].to_numpy(),
            "Datetime": df["datetime"].to_numpy(),
        }
    )


__all__ = ["MarketDataService", "UpdateResult", "build_default_service", "to_legacy_frame", "empty_candles", "find_gaps"]
