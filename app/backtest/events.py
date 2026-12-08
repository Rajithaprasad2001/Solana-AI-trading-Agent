"""Typed simulation events and the chronological event log.

Every state change of a simulation is an event with a UTC-ms timestamp. Events
are appended in processing order and the log refuses any event older than the
last one (``ChronologyError``): the clock can only move forward. Within one
candle the order is fixed:

    candle open  (t)        MARKET_DATA, ORDER_FILLED / ORDER_REJECTED (pending orders), FUNDING,
                            STOP_LOSS / TAKE_PROFIT / LIQUIDATION when the open gaps through a level
    inside the candle       STOP_LOSS / TAKE_PROFIT / LIQUIDATION (stamped at the candle close,
                            ``intrabar=True``: the exact time inside the candle is unknown)
    candle close (t+step)   CANDLE, POSITION_UPDATE, PORTFOLIO_UPDATE, SIGNAL, RISK_DECISION,
                            ORDER_SUBMITTED (filled no earlier than the next candle's open)
"""

from __future__ import annotations

from dataclasses import dataclass, field

MARKET_DATA = "market_data"
CANDLE = "candle"
SIGNAL = "signal"
RISK_DECISION = "risk_decision"
ORDER_SUBMITTED = "order_submitted"
ORDER_FILLED = "order_filled"
ORDER_REJECTED = "order_rejected"
ORDER_CANCELLED = "order_cancelled"
STOP_LOSS = "stop_loss"
TAKE_PROFIT = "take_profit"
LIQUIDATION = "liquidation"
FUNDING = "funding"
POSITION_UPDATE = "position_update"
PORTFOLIO_UPDATE = "portfolio_update"
KILL_SWITCH = "kill_switch"

KINDS = (MARKET_DATA, CANDLE, SIGNAL, RISK_DECISION, ORDER_SUBMITTED, ORDER_FILLED, ORDER_REJECTED, ORDER_CANCELLED,
         STOP_LOSS, TAKE_PROFIT, LIQUIDATION, FUNDING, POSITION_UPDATE, PORTFOLIO_UPDATE, KILL_SWITCH)


class ChronologyError(RuntimeError):
    """An event (or input) would move the simulation clock backwards, or use data from the future."""


@dataclass(frozen=True)
class Event:
    seq: int
    ts: int
    kind: str
    data: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {**{("order_kind" if k == "kind" else k): v for k, v in self.data.items()},
                "seq": self.seq, "ts": self.ts, "kind": self.kind}


class EventLog:
    """Append-only, chronological. ``keep`` limits which kinds are stored (all are counted)."""

    def __init__(self, keep=None, start_seq: int = 0, last_ts: int | None = None) -> None:
        self.keep = None if keep is None else frozenset(keep)
        self.seq = start_seq
        self.last_ts = last_ts
        self.events: list[Event] = []
        self.counts: dict[str, int] = {}
        self.listeners: list = []

    def emit(self, ts: int, kind: str, /, **data) -> Event:
        if kind not in KINDS:
            raise ValueError(f"unknown event kind {kind!r}")
        ts = int(ts)
        if self.last_ts is not None and ts < self.last_ts:
            raise ChronologyError(f"{kind} at {ts} is before the previous event at {self.last_ts}")
        self.seq += 1
        self.last_ts = ts
        ev = Event(self.seq, ts, kind, data)
        self.counts[kind] = self.counts.get(kind, 0) + 1
        if self.keep is None or kind in self.keep:
            self.events.append(ev)
        for fn in self.listeners:
            fn(ev)
        return ev

    def of(self, kind: str) -> list[Event]:
        return [e for e in self.events if e.kind == kind]


__all__ = ["ChronologyError", "Event", "EventLog", "KINDS"] + [k.upper() for k in KINDS]
