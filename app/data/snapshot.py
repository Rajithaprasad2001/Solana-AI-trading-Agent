"""Reproducible data snapshots: fixed, fingerprinted dataset boundaries (Phase 7, part A).

A snapshot pins, for one symbol, exactly which cached candles an experiment may use:

    per timeframe:   start_ms <= open time   and   open time + timeframe <= end_ms

- ``end_ms`` is a CLOSE-time bound in UTC epoch milliseconds. A candle belongs to
  the snapshot only if it had closed by ``end_ms``, on every timeframe, so a
  higher-timeframe candle that was still forming at ``end_ms`` is never used.
- ``start_ms`` is pinned per timeframe when the snapshot is created (the first
  cached candle at or after the requested start). A later backfill of older
  history therefore cannot change the dataset either.
- Every timeframe is fingerprinted (sha256 of the canonical candle bytes). The
  snapshot fingerprint covers the boundaries and every timeframe fingerprint.

``SnapshotMarketData`` is a read-only view of ``MarketDataService`` that serves
only snapshot candles. It verifies the fingerprints first, so an experiment
either sees exactly the pinned data or fails loudly. Its clock is frozen at
``end_ms``, and it refuses to download anything.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from app.data.timeframes import timeframe_to_ms
from app.data.validation import CANDLE_COLUMNS, add_datetime, find_gaps

FORMAT = "snapshot-v1"
BOUNDARY_RULE = ("candle included iff start_ms <= open_time and open_time + timeframe <= end_ms "
                 "(closed by end_ms); times are UTC epoch milliseconds, candle open times")
DEFAULT_SNAPSHOT_DIR = Path("data/snapshots")


class SnapshotError(RuntimeError):
    """A snapshot cannot be created or used as requested."""


class SnapshotMismatchError(SnapshotError):
    """The cached candles no longer match the snapshot fingerprints."""


class SnapshotReadOnlyError(SnapshotError):
    """Something tried to download or change data through a snapshot."""


# ------------------------------------------------------------------ times

def parse_utc(value: str | int | float) -> int:
    """UTC epoch milliseconds from epoch ms or an ISO-8601 string with an explicit UTC designator.

    Naive strings ("2026-12-07T18:00") and non-UTC offsets are rejected: a
    dataset boundary must never depend on the machine's local time zone.
    """
    if isinstance(value, bool):
        raise ValueError("a timestamp cannot be a boolean")
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError("epoch milliseconds must be an integer")
        return int(value)
    text = str(value).strip()
    if text.lstrip("-").isdigit():
        return int(text)
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        raise ValueError(f"not an ISO-8601 timestamp: {text!r} (example: 2026-12-07T18:00:00Z)") from None
    if dt.tzinfo is None:
        raise ValueError(f"timestamp {text!r} has no time zone; give UTC explicitly, e.g. {text}Z")
    if dt.utcoffset() != pd.Timedelta(0):
        raise ValueError(f"timestamp {text!r} is not UTC; use a Z or +00:00 suffix")
    return int(round(dt.timestamp() * 1000))


def iso_utc(ms: int | None) -> str | None:
    if ms is None:
        return None
    dt = datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S") + (f".{int(ms) % 1000:03d}" if int(ms) % 1000 else "") + "Z"


# ---------------------------------------------------------- candle helpers

def candles_fingerprint(candles: pd.DataFrame) -> str:
    """sha256 of the canonical candle bytes (sorted unique timestamps, int64 + float64, little-endian)."""
    ts = candles["timestamp"].to_numpy(dtype="int64")
    if ts.size and not (np.diff(ts) > 0).all():
        raise SnapshotError("candles must be sorted by timestamp without duplicates")
    h = hashlib.sha256()
    h.update(f"{FORMAT}|{','.join(CANDLE_COLUMNS)}|{ts.size}|".encode())
    h.update(np.ascontiguousarray(ts, dtype="<i8").tobytes())
    for col in CANDLE_COLUMNS[1:]:
        h.update(np.ascontiguousarray(candles[col].to_numpy(dtype="float64"), dtype="<f8").tobytes())
    return h.hexdigest()


def bound_candles(candles: pd.DataFrame, timeframe: str, end_ms: int, start_ms: int | None = None) -> pd.DataFrame:
    """Candles closed by ``end_ms`` (and opened at or after ``start_ms``), canonical columns only."""
    step = timeframe_to_ms(timeframe)
    ts = candles["timestamp"].to_numpy(dtype="int64")
    keep = ts + step <= int(end_ms)
    if start_ms is not None:
        keep &= ts >= int(start_ms)
    return candles.loc[keep, list(CANDLE_COLUMNS)].reset_index(drop=True)


# --------------------------------------------------------------- manifest

@dataclass(frozen=True)
class TimeframeSlice:
    timeframe: str
    start_ms: int               # first open time included (pinned)
    rows: int
    first_open_ms: int
    last_open_ms: int
    gaps: int
    missing_candles: int
    sha256: str

    @property
    def last_close_ms(self) -> int:
        return self.last_open_ms + timeframe_to_ms(self.timeframe)

    def to_dict(self) -> dict:
        return {"start_ms": self.start_ms, "start": iso_utc(self.start_ms), "rows": self.rows,
                "first_open_ms": self.first_open_ms, "first_open": iso_utc(self.first_open_ms),
                "last_open_ms": self.last_open_ms, "last_open": iso_utc(self.last_open_ms),
                "last_close_ms": self.last_close_ms, "last_close": iso_utc(self.last_close_ms),
                "gaps": self.gaps, "missing_candles": self.missing_candles, "sha256": self.sha256}

    @classmethod
    def from_dict(cls, timeframe: str, d: dict) -> TimeframeSlice:
        return cls(timeframe=timeframe, start_ms=int(d["start_ms"]), rows=int(d["rows"]),
                   first_open_ms=int(d["first_open_ms"]), last_open_ms=int(d["last_open_ms"]),
                   gaps=int(d["gaps"]), missing_candles=int(d["missing_candles"]), sha256=str(d["sha256"]))


@dataclass(frozen=True)
class DataSnapshot:
    symbol: str
    source: str
    end_ms: int
    timeframes: dict[str, TimeframeSlice]
    created_at: str
    name: str | None = None
    notes: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def fingerprint(self) -> str:
        body = {"format": FORMAT, "symbol": self.symbol, "source": self.source, "end_ms": self.end_ms,
                "boundary_rule": BOUNDARY_RULE,
                "timeframes": {tf: {"start_ms": s.start_ms, "rows": s.rows, "sha256": s.sha256}
                               for tf, s in sorted(self.timeframes.items())}}
        return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    @property
    def snapshot_id(self) -> str:
        end = datetime.fromtimestamp(self.end_ms / 1000, tz=timezone.utc)
        return f"{self.symbol.replace('/', '')}-{end:%Y%m%dT%H%M%SZ}-{self.fingerprint[:12]}"

    def slice(self, timeframe: str) -> TimeframeSlice:
        try:
            return self.timeframes[timeframe]
        except KeyError:
            raise SnapshotError(f"snapshot {self.snapshot_id} has no {timeframe} candles; "
                                f"it covers {sorted(self.timeframes)}") from None

    def to_dict(self) -> dict:
        return {"format": FORMAT, "snapshot_id": self.snapshot_id, "name": self.name, "symbol": self.symbol,
                "source": self.source, "end_ms": self.end_ms, "end": iso_utc(self.end_ms),
                "boundary_rule": BOUNDARY_RULE, "fingerprint": self.fingerprint,
                "timeframes": {tf: s.to_dict() for tf, s in self.timeframes.items()},
                "created_at": self.created_at, "notes": self.notes, **({"extra": self.extra} if self.extra else {})}

    @classmethod
    def from_dict(cls, d: dict) -> DataSnapshot:
        if d.get("format") != FORMAT:
            raise SnapshotError(f"unsupported snapshot format {d.get('format')!r} (expected {FORMAT})")
        snap = cls(symbol=d["symbol"], source=d["source"], end_ms=int(d["end_ms"]),
                   timeframes={tf: TimeframeSlice.from_dict(tf, s) for tf, s in d["timeframes"].items()},
                   created_at=d["created_at"], name=d.get("name"), notes=d.get("notes", ""),
                   extra=d.get("extra", {}))
        if d.get("fingerprint") != snap.fingerprint:
            raise SnapshotError("snapshot manifest is inconsistent: its fingerprint does not match its contents")
        return snap

    def save(self, path: str | Path) -> Path:
        """Write the manifest. An existing file is kept if it describes the same snapshot, else refused."""
        path = Path(path)
        if path.exists():
            existing = load_snapshot(path)
            if existing.fingerprint == self.fingerprint:
                return path
            raise FileExistsError(f"{path} already holds a different snapshot ({existing.snapshot_id}); "
                                  "snapshot manifests are never overwritten")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(self.to_dict(), indent=1) + "\n")
        tmp.replace(path)
        return path


def load_snapshot(path: str | Path) -> DataSnapshot:
    return DataSnapshot.from_dict(json.loads(Path(path).read_text()))


# ----------------------------------------------------------------- create

def create_snapshot(data, symbol: str, timeframes: list[str] | tuple[str, ...], end_ms: int, *,
                    start_ms: int | None = None, name: str | None = None, notes: str = "") -> DataSnapshot:
    """Pin the cached candles of ``timeframes`` closed by ``end_ms``.

    Refuses an ``end_ms`` in the future, and a timeframe whose cache does not yet
    reach ``end_ms``: in both cases candles added later would change the dataset.
    """
    end_ms = int(end_ms)
    now = int(data.source.now_ms())
    if end_ms > now:
        raise SnapshotError(f"end {iso_utc(end_ms)} is in the future (now {iso_utc(now)}): candles that close "
                            "later would change the snapshot")
    if start_ms is not None and int(start_ms) >= end_ms:
        raise SnapshotError("start must be before end")
    slices = {}
    for tf in dict.fromkeys(timeframes):
        step = timeframe_to_ms(tf)
        meta = data.info(symbol, tf)
        if not meta:
            raise SnapshotError(f"no {tf} candles cached for {symbol}; run: python -m app.data backfill --timeframe {tf}")
        latest_closable_open = (end_ms // step) * step - step
        if int(meta["last_timestamp"]) < latest_closable_open:
            raise SnapshotError(
                f"the {tf} cache ends at {iso_utc(int(meta['last_timestamp']))} (open), before the last {tf} candle "
                f"that closed by {iso_utc(end_ms)}: update the cache (python -m app.data update --timeframe {tf}) "
                "or choose an earlier end")
        candles = bound_candles(data.get_candles(symbol, tf), tf, end_ms, start_ms)
        if candles.empty:
            raise SnapshotError(f"no {tf} candles between {iso_utc(start_ms)} and {iso_utc(end_ms)}")
        ts = candles["timestamp"].to_numpy(dtype="int64")
        gaps = find_gaps(ts, tf)
        slices[tf] = TimeframeSlice(timeframe=tf, start_ms=int(ts[0]), rows=int(ts.size), first_open_ms=int(ts[0]),
                                    last_open_ms=int(ts[-1]), gaps=len(gaps),
                                    missing_candles=int(sum(g.missing for g in gaps)),
                                    sha256=candles_fingerprint(candles))
    return DataSnapshot(symbol=symbol, source=data.source.name, end_ms=end_ms, timeframes=slices,
                        created_at=iso_utc(now), name=name, notes=notes)


# -------------------------------------------------------------- read view

class _FrozenClock:
    """Stands in for the exchange source: its clock is the snapshot end, and it never downloads."""

    def __init__(self, name: str, now_ms: int) -> None:
        self.name = name
        self._now = int(now_ms)

    def now_ms(self) -> int:
        return self._now

    def fetch_ohlcv(self, *args, **kwargs):
        raise SnapshotReadOnlyError("a snapshot never downloads candles")


class SnapshotMarketData:
    """Read-only, bounded view of a MarketDataService (same read API).

    ``get_candles`` serves only snapshot candles; ``update``/``backfill`` raise;
    ``source.now_ms()`` returns the snapshot end, so every "latest closed candle"
    computation sees the market exactly as it was at ``end_ms``.
    """

    def __init__(self, data, snapshot: DataSnapshot, *, verify: bool = True) -> None:
        if data.source.name != snapshot.source:
            raise SnapshotError(f"snapshot was taken from {snapshot.source!r}, the data service reads {data.source.name!r}")
        self._data = data
        self.snapshot = snapshot
        self.source = _FrozenClock(snapshot.source, snapshot.end_ms)
        self._frames: dict[str, pd.DataFrame] = {}
        if verify:
            self.verify()

    @property
    def timeframes(self) -> list[str]:
        return list(self.snapshot.timeframes)

    def _bounded(self, timeframe: str) -> pd.DataFrame:
        s = self.snapshot.slice(timeframe)
        return bound_candles(self._data.get_candles(self.snapshot.symbol, timeframe), timeframe,
                             self.snapshot.end_ms, s.start_ms)

    def verify(self) -> dict:
        """Recompute every timeframe fingerprint from the cache; raise if anything changed."""
        problems = []
        for tf, s in self.snapshot.timeframes.items():
            df = self._bounded(tf)
            sha = candles_fingerprint(df)
            if sha != s.sha256 or len(df) != s.rows:
                first = int(df["timestamp"].iloc[0]) if len(df) else None
                last = int(df["timestamp"].iloc[-1]) if len(df) else None
                problems.append(f"{tf}: expected {s.rows} rows {iso_utc(s.first_open_ms)}..{iso_utc(s.last_open_ms)} "
                                f"sha {s.sha256[:12]}, cache now gives {len(df)} rows "
                                f"{iso_utc(first)}..{iso_utc(last)} sha {sha[:12]}")
            else:
                self._frames[tf] = df
        if problems:
            raise SnapshotMismatchError(f"snapshot {self.snapshot.snapshot_id} does not match the cache "
                                        "(candles were revised, removed or added inside the boundary): "
                                        + "; ".join(problems))
        return {"snapshot_id": self.snapshot.snapshot_id, "fingerprint": self.snapshot.fingerprint,
                "timeframes": {tf: s.rows for tf, s in self.snapshot.timeframes.items()}, "verified": True}

    def get_candles(self, symbol: str, timeframe: str, *, start_ms: int | None = None, end_ms: int | None = None,
                    limit: int | None = None) -> pd.DataFrame:
        """Same contract as MarketDataService.get_candles, restricted to the snapshot."""
        if symbol != self.snapshot.symbol:
            raise SnapshotError(f"snapshot {self.snapshot.snapshot_id} is for {self.snapshot.symbol}, not {symbol}")
        if timeframe not in self._frames:
            self._frames[timeframe] = self._bounded(timeframe)  # raises for timeframes outside the snapshot
        df = self._frames[timeframe]
        if start_ms is not None:
            df = df[df["timestamp"] >= start_ms]
        if end_ms is not None:
            df = df[df["timestamp"] < end_ms]
        if limit is not None:
            df = df.tail(limit)
        return add_datetime(df.reset_index(drop=True))

    def get_latest_closed(self, symbol: str, timeframe: str, count: int, *, refresh: bool = True) -> pd.DataFrame:
        if refresh:
            raise SnapshotReadOnlyError("a snapshot cannot be refreshed; call with refresh=False")
        return self.get_candles(symbol, timeframe, limit=count)

    def info(self, symbol: str, timeframe: str) -> dict | None:
        if symbol != self.snapshot.symbol or timeframe not in self.snapshot.timeframes:
            return None
        s = self.snapshot.timeframes[timeframe]
        return {"symbol": symbol, "timeframe": timeframe, "source": self.snapshot.source, "rows": s.rows,
                "first_timestamp": s.first_open_ms, "last_timestamp": s.last_open_ms, "gap_count": s.gaps,
                "missing_candles": s.missing_candles, "snapshot_id": self.snapshot.snapshot_id}

    def update(self, *args, **kwargs):
        raise SnapshotReadOnlyError("snapshot data is read-only: update the live cache and create a new snapshot")

    backfill = update
