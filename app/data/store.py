"""Parquet candle cache: one file per (exchange, symbol, timeframe).

Layout:  <root>/<exchange>/<BASE_QUOTE>/<timeframe>.parquet
Metadata (symbol, timeframe, source, units, coverage, gap stats) is stored in
the Parquet file's key-value metadata under the ``solana_agent`` key.
Writes are atomic (temp file + rename), so a crash never leaves a torn file.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from app.core.logging import get_logger
from app.data.validation import CANDLE_COLUMNS, empty_candles

log = get_logger(__name__)

METADATA_KEY = b"solana_agent"
SCHEMA_VERSION = 1


class ParquetCandleStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def path(self, exchange: str, symbol: str, timeframe: str) -> Path:
        safe_symbol = symbol.replace("/", "_").replace(":", "_")
        return self.root / exchange / safe_symbol / f"{timeframe}.parquet"

    def exists(self, exchange: str, symbol: str, timeframe: str) -> bool:
        return self.path(exchange, symbol, timeframe).exists()

    def read(self, exchange: str, symbol: str, timeframe: str) -> pd.DataFrame:
        path = self.path(exchange, symbol, timeframe)
        if not path.exists():
            return empty_candles()
        df = pq.read_table(path, columns=CANDLE_COLUMNS).to_pandas()
        df["timestamp"] = df["timestamp"].astype("int64")
        return df

    def read_metadata(self, exchange: str, symbol: str, timeframe: str) -> dict | None:
        path = self.path(exchange, symbol, timeframe)
        if not path.exists():
            return None
        raw = (pq.read_schema(path).metadata or {}).get(METADATA_KEY)
        return json.loads(raw) if raw else None

    def write(
        self,
        df: pd.DataFrame,
        exchange: str,
        symbol: str,
        timeframe: str,
        metadata: dict,
    ) -> Path:
        path = self.path(exchange, symbol, timeframe)
        path.parent.mkdir(parents=True, exist_ok=True)

        table = pa.Table.from_pandas(df[CANDLE_COLUMNS], preserve_index=False)
        meta = dict(table.schema.metadata or {})
        meta[METADATA_KEY] = json.dumps(
            {"schema_version": SCHEMA_VERSION, **metadata}, sort_keys=True
        ).encode()
        table = table.replace_schema_metadata(meta)

        tmp = path.with_suffix(".parquet.tmp")
        pq.write_table(table, tmp, compression="zstd")
        os.replace(tmp, path)
        return path


def merge_candles(existing: pd.DataFrame, new: pd.DataFrame) -> tuple[pd.DataFrame, list[int]]:
    """Union by timestamp. On overlap the newer fetch wins; conflicts are returned."""
    if existing.empty:
        return new.reset_index(drop=True), []
    if new.empty:
        return existing.reset_index(drop=True), []

    overlap = existing.merge(new, on="timestamp", suffixes=("_old", "_new"))
    conflicts: list[int] = []
    if not overlap.empty:
        changed = pd.Series(False, index=overlap.index)
        for column in CANDLE_COLUMNS[1:]:
            changed |= overlap[f"{column}_old"] != overlap[f"{column}_new"]
        conflicts = overlap.loc[changed, "timestamp"].astype("int64").tolist()
        if conflicts:
            log.warning(
                "store.revised_candles",
                extra={"count": len(conflicts), "timestamps": conflicts[:20]},
            )

    merged = (
        pd.concat([existing[~existing["timestamp"].isin(new["timestamp"])], new])
        .sort_values("timestamp")
        .reset_index(drop=True)
    )
    return merged, conflicts
