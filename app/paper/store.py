"""Persistent paper-trading storage: one SQLite file per paper account (stdlib, transactional).

Until the database phase (PostgreSQL) this is the system of record. Every
processed candle is committed in ONE transaction: the new simulation state,
its events, submitted orders, closed trades, the equity point and the latest
signal decision. A crash mid-candle rolls everything back, and the candle is
processed again from the last committed state, producing the same events
(the simulation is deterministic). ``orders.order_id`` is a primary key, so
an order can never be recorded twice, even if a bug re-submitted it.
A lock file keeps a second process from writing to the same account.
"""

from __future__ import annotations

import fcntl
import json
import os
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS state (
    id INTEGER PRIMARY KEY CHECK (id = 1), last_close_ts INTEGER, state_json TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY, ts INTEGER NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL, recorded_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS events_kind ON events (kind, ts);
CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY, kind TEXT NOT NULL, signal_id TEXT, submitted_ts INTEGER NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS trades (
    position_id TEXT PRIMARY KEY, entry_ts INTEGER NOT NULL, exit_ts INTEGER NOT NULL, net_pnl TEXT NOT NULL,
    data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS equity (
    ts INTEGER PRIMARY KEY, equity TEXT NOT NULL, balance TEXT NOT NULL, exposure TEXT NOT NULL,
    drawdown TEXT NOT NULL, open_positions INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS decisions (
    close_ts INTEGER PRIMARY KEY, status TEXT, direction TEXT, signal_id TEXT, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS health (
    id INTEGER PRIMARY KEY CHECK (id = 1), data TEXT NOT NULL, updated_at TEXT NOT NULL);
"""


class StoreError(RuntimeError):
    pass


class StoreLocked(StoreError):
    """Another process holds the account."""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class PaperStore:
    backend = "sqlite"

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock_fh = None

    @property
    def name(self) -> str:
        return self.path.stem

    # ------------------------------------------------------------ plumbing
    def connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.path, isolation_level=None, timeout=10)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=FULL")
        con.execute("PRAGMA foreign_keys=ON")
        return con

    @property
    def exists(self) -> bool:
        return self.path.exists()

    def create(self, meta: dict, state: dict, last_close_ts: int) -> None:
        if self.path.exists():
            raise StoreError(f"{self.path} already exists: a paper account is never overwritten "
                             "(choose another --name, or remove the file yourself after review)")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = self.connect()
        try:
            con.executescript(SCHEMA)
            with self.tx(con):
                for k, v in {**meta, "schema_version": SCHEMA_VERSION, "created_at": now_iso()}.items():
                    con.execute("INSERT INTO meta (key, value) VALUES (?, ?)", (k, json.dumps(v)))
                con.execute("INSERT INTO state (id, last_close_ts, state_json, updated_at) VALUES (1, ?, ?, ?)",
                            (last_close_ts, json.dumps(state), now_iso()))
        finally:
            con.close()

    @contextmanager
    def tx(self, con: sqlite3.Connection):
        con.execute("BEGIN IMMEDIATE")
        try:
            yield con
        except BaseException:
            con.execute("ROLLBACK")
            raise
        else:
            con.execute("COMMIT")

    @contextmanager
    def exclusive(self):
        """Single-writer lock for the duration of a step (non-blocking: a second process fails fast)."""
        lock_path = self.path.with_suffix(self.path.suffix + ".lock")
        fh = open(lock_path, "a+")
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fh.close()
            raise StoreLocked(f"{self.path} is in use by another paper-trading process") from None
        try:
            fh.seek(0)
            fh.truncate()
            fh.write(f"{os.getpid()} {now_iso()}\n")
            fh.flush()
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)
            fh.close()

    # --------------------------------------------------------------- reads
    def meta(self) -> dict:
        con = self.connect()
        try:
            return {k: json.loads(v) for k, v in con.execute("SELECT key, value FROM meta")}
        finally:
            con.close()

    def load_state(self) -> tuple[int | None, dict]:
        if not self.path.exists():
            raise StoreError(f"no paper account at {self.path}: run `python -m app.paper init` first")
        con = self.connect()
        try:
            row = con.execute("SELECT last_close_ts, state_json FROM state WHERE id = 1").fetchone()
        finally:
            con.close()
        if row is None:
            raise StoreError(f"{self.path} has no state row")
        return row[0], json.loads(row[1])

    def query(self, sql: str, args=()) -> list[tuple]:
        con = self.connect()
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()

    # Named reads (shared with the PostgreSQL store; callers never pass SQL).
    def equity_series(self) -> list[tuple[int, str]]:
        return [(ts, eq) for ts, eq in self.query("SELECT ts, equity FROM equity ORDER BY ts")]

    def recent_trades(self, limit: int = 10) -> list[dict]:
        return [json.loads(r[0]) for r in self.query("SELECT data FROM trades ORDER BY exit_ts DESC LIMIT ?",
                                                     (limit,))]

    def latest_decision(self) -> dict | None:
        rows = self.query("SELECT data FROM decisions ORDER BY close_ts DESC LIMIT 1")
        return json.loads(rows[0][0]) if rows else None

    def latest_event(self, kind: str) -> dict | None:
        rows = self.query("SELECT data FROM events WHERE kind = ? ORDER BY seq DESC LIMIT 1", (kind,))
        return json.loads(rows[0][0]) if rows else None

    def tail_events(self, n: int) -> list[str]:
        return [r[0] for r in reversed(self.query("SELECT data FROM events ORDER BY seq DESC LIMIT ?", (n,)))]

    def tail_trades(self, n: int) -> list[str]:
        return [r[0] for r in reversed(self.query("SELECT data FROM trades ORDER BY exit_ts DESC LIMIT ?", (n,)))]

    def count(self, table: str) -> int:
        if table not in ("events", "orders", "trades", "equity", "decisions"):
            raise ValueError(table)
        return self.query(f"SELECT COUNT(*) FROM {table}")[0][0]

    # -------------------------------------------------------------- writes
    def commit_candle(self, *, expected_last_ts: int | None, close_ts: int, state: dict, events: list[dict],
                      orders: list[dict], trades: list[dict], equity: tuple | None, decision: dict | None,
                      signal: dict | None = None, fail_after: str | None = None) -> None:
        """Persist one processed candle atomically. ``expected_last_ts`` guards against a concurrent writer
        or a replay: the stored state must still be the one this candle was processed from.
        ``signal`` (the full signal record) is kept by the PostgreSQL store; the SQLite schema keeps only the
        decision summary, exactly as in Phase 9.
        ``fail_after`` is a test hook that raises inside the transaction (crash simulation)."""
        con = self.connect()
        try:
            with self.tx(con):
                cur = con.execute("SELECT last_close_ts FROM state WHERE id = 1").fetchone()[0]
                if cur != expected_last_ts:
                    raise StoreError(f"state moved on ({cur} != expected {expected_last_ts}): candle {close_ts} "
                                     "was already processed")
                rec = now_iso()
                con.executemany("INSERT INTO events (seq, ts, kind, data, recorded_at) VALUES (?, ?, ?, ?, ?)",
                                [(e["seq"], e["ts"], e["kind"], json.dumps(e, default=str), rec) for e in events])
                if fail_after == "events":
                    raise RuntimeError("simulated crash after writing events")
                con.executemany("INSERT INTO orders (order_id, kind, signal_id, submitted_ts, data) "
                                "VALUES (?, ?, ?, ?, ?)",
                                [(o["order_id"], o["order_kind"], o.get("signal_id"), o["ts"], json.dumps(o))
                                 for o in orders])
                con.executemany("INSERT INTO trades (position_id, entry_ts, exit_ts, net_pnl, data) "
                                "VALUES (?, ?, ?, ?, ?)",
                                [(t["position_id"], t["entry_ts"], t["exit_ts"], t["net_pnl"],
                                  json.dumps(t, default=str)) for t in trades])
                if equity is not None:
                    con.execute("INSERT INTO equity (ts, equity, balance, exposure, drawdown, open_positions) "
                                "VALUES (?, ?, ?, ?, ?, ?)", equity)
                if decision is not None:
                    con.execute("INSERT OR REPLACE INTO decisions (close_ts, status, direction, signal_id, data) "
                                "VALUES (?, ?, ?, ?, ?)", (decision["close_ts"], decision.get("status"),
                                                          decision.get("direction"), decision.get("signal_id"),
                                                          json.dumps(decision, default=str)))
                if fail_after == "orders":
                    raise RuntimeError("simulated crash before the state update")
                con.execute("UPDATE state SET last_close_ts = ?, state_json = ?, updated_at = ? WHERE id = 1",
                            (close_ts, json.dumps(state, default=str), rec))
        finally:
            con.close()

    def update_state(self, mutate, *, reason: str) -> dict:
        """Change the stored state outside candle processing (kill switch commands)."""
        con = self.connect()
        try:
            with self.tx(con):
                last, raw = con.execute("SELECT last_close_ts, state_json FROM state WHERE id = 1").fetchone()
                state = json.loads(raw)
                mutate(state)
                con.execute("UPDATE state SET state_json = ?, updated_at = ? WHERE id = 1",
                            (json.dumps(state, default=str), now_iso()))
                return state
        finally:
            con.close()

    def set_health(self, data: dict) -> None:
        con = self.connect()
        try:
            with self.tx(con):
                con.execute("INSERT OR REPLACE INTO health (id, data, updated_at) VALUES (1, ?, ?)",
                            (json.dumps(data, default=str), now_iso()))
        finally:
            con.close()

    def health(self) -> dict | None:
        rows = self.query("SELECT data, updated_at FROM health WHERE id = 1")
        return {**json.loads(rows[0][0]), "updated_at": rows[0][1]} if rows else None


def wall_ms() -> int:
    return int(time.time() * 1000)


__all__ = ["PaperStore", "StoreError", "StoreLocked", "SCHEMA_VERSION", "wall_ms"]
