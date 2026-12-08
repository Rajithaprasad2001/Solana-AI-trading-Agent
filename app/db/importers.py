"""Load existing project data into PostgreSQL. Sources are only READ (Parquet cache, Phase 9 results JSON).

- Candles: one transaction per call. A candle already stored with identical values is skipped (idempotent);
  one stored with DIFFERENT values is a conflict: the whole import is rolled back, nothing is overwritten.
- Backtest results: each run gets a new ``run_id`` (UUID). ``import_key`` (file sha256 + run key) makes
  re-importing the same file a no-op instead of a silent duplicate; a re-run of the same configuration in a
  new results file is a new run.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pandas as pd
from sqlalchemy import Engine, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.data.timeframes import timeframe_to_ms
from app.db.models import BacktestRun, MarketCandle
from app.db.session import session_scope
from app.db.timeutil import ms_to_dt

CHUNK = 5000
PRICE_COLS = ("open", "high", "low", "close", "volume")


class ImportConflict(RuntimeError):
    """Stored data disagrees with the source; nothing was written."""


def _dec(x) -> Decimal | None:
    if x is None:
        return None
    if isinstance(x, float):
        return Decimal(repr(x))          # shortest round-trip repr = the exchange's decimal string
    return Decimal(str(x))


@dataclass
class CandleImport:
    symbol: str
    timeframe: str
    source_rows: int = 0
    inserted: int = 0
    already_stored: int = 0
    conflicts: list = field(default_factory=list)


def import_candles(engine: Engine, df: pd.DataFrame, *, symbol: str, timeframe: str,
                   source: str = "binance") -> CandleImport:
    step = timeframe_to_ms(timeframe)
    out = CandleImport(symbol, timeframe, source_rows=len(df))
    rows = [{"symbol": symbol, "timeframe": timeframe, "open_time": ms_to_dt(int(r.timestamp)),
             "close_time": ms_to_dt(int(r.timestamp) + step), "open": _dec(float(r.open)),
             "high": _dec(float(r.high)), "low": _dec(float(r.low)), "close": _dec(float(r.close)),
             "volume": _dec(float(r.volume)), "source": source} for r in df.itertuples(index=False)]
    with session_scope(engine) as s:
        for i in range(0, len(rows), CHUNK):
            chunk = rows[i:i + CHUNK]
            stmt = (pg_insert(MarketCandle).values(chunk)
                    .on_conflict_do_nothing(index_elements=["symbol", "timeframe", "open_time"])
                    .returning(MarketCandle.open_time))
            inserted = set(s.scalars(stmt))
            out.inserted += len(inserted)
            skipped = {r["open_time"]: r for r in chunk if r["open_time"] not in inserted}
            if not skipped:
                continue
            stored = s.execute(select(MarketCandle.open_time, *[getattr(MarketCandle, c) for c in PRICE_COLS])
                               .where(MarketCandle.symbol == symbol, MarketCandle.timeframe == timeframe,
                                      MarketCandle.open_time.in_(list(skipped)))).all()
            for row in stored:
                new = skipped[row[0]]
                if any(row[k + 1] != new[c] for k, c in enumerate(PRICE_COLS)):
                    out.conflicts.append({"open_time": row[0].isoformat(),
                                          "stored": [str(v) for v in row[1:]],
                                          "source": [str(new[c]) for c in PRICE_COLS]})
                else:
                    out.already_stored += 1
        if out.conflicts:
            raise ImportConflict(f"{len(out.conflicts)} stored candles differ from the source "
                                 f"(first: {out.conflicts[0]}); import rolled back, nothing overwritten")
    return out


def import_candles_from_cache(engine: Engine, cache_dir: str | Path, *, exchange: str, symbol: str,
                              timeframe: str) -> CandleImport:
    from app.data.store import ParquetCandleStore
    df = ParquetCandleStore(cache_dir).read(exchange, symbol, timeframe)
    return import_candles(engine, df, symbol=symbol, timeframe=timeframe, source=exchange)


# ------------------------------------------------------------------ backtests
def _iso(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def file_sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def backtest_row(run: dict, *, header: dict, source: str, import_key: str | None, symbol: str = "SOL/USDT",
                 timeframe: str = "1h", run_id: str | None = None) -> dict:
    m = run.get("metrics") or {}
    details = {k: v for k, v in run.items() if k != "metrics"}
    details["source_header"] = {k: v for k, v in header.items() if k != "runs"}
    details["note"] = "values from the compact Phase 9 results file (metrics rounded for reporting)"
    return {"run_id": run_id or str(uuid.uuid4()), "import_key": import_key, "strategy": run["strategy"],
            "symbol": symbol, "timeframe": timeframe, "mode": run["mode"], "period": run.get("period"),
            "variant": run.get("variant"), "protocol_version": header.get("protocol_version"),
            "protocol_hash": header.get("protocol_sha256"), "dataset_id": header.get("snapshot_id"),
            "dataset_fingerprint": header.get("snapshot_fingerprint"),
            "result_fingerprint": run.get("result_fingerprint"), "experiment_id": run.get("experiment_id"),
            "backtest_config_id": run.get("backtest_config_id"), "risk_config_id": run.get("risk_config_id"),
            "code_commit": None, "start_time": _iso(run["start"]), "end_time": _iso(run["end"]),
            "initial_balance": _dec(m.get("initial_balance")), "final_balance": _dec(m.get("final_balance")),
            "net_return": _dec(m.get("net_return")), "max_drawdown": _dec(m.get("max_drawdown")),
            "total_trades": int(m.get("trades") or 0),
            "verdict": (m.get("verdict") or {}).get("code") if isinstance(m.get("verdict"), dict) else m.get("verdict"),
            "status": "completed", "source": source, "metrics": json.loads(json.dumps(m)), "details": details}


@dataclass
class BacktestImport:
    source: str
    runs: int = 0
    inserted: int = 0
    already_imported: int = 0
    run_ids: list = field(default_factory=list)


def import_backtest_results(engine: Engine, path: str | Path) -> BacktestImport:
    path = Path(path)
    digest = file_sha256(path)
    data = json.loads(path.read_text())
    out = BacktestImport(source=str(path))
    with session_scope(engine) as s:
        keys = {}
        for run in data["runs"]:
            key = f"{digest[:16]}:{run.get('period')}:{run['mode']}:{run['strategy']}:{run.get('variant')}"
            if key in keys:
                raise ImportConflict(f"two runs in {path.name} share the key {key}")
            keys[key] = run
        out.runs = len(keys)
        existing = set(s.scalars(select(BacktestRun.import_key).where(BacktestRun.import_key.in_(list(keys)))))
        for key, run in keys.items():
            if key in existing:
                out.already_imported += 1
                continue
            row = backtest_row(run, header=data, source=f"{path.name}@sha256:{digest}", import_key=key)
            s.add(BacktestRun(**row))
            out.inserted += 1
            out.run_ids.append(row["run_id"])
    return out


__all__ = ["BacktestImport", "CandleImport", "ImportConflict", "backtest_row", "file_sha256",
           "import_backtest_results", "import_candles", "import_candles_from_cache"]
