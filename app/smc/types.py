"""Plain data objects produced by the SMC engine.

Timestamps are UTC epoch milliseconds:

- ``detection_ts``    OPEN time of the candle the object is anchored to
                      (pivot candle, break candle, FVG middle candle, OB candle, ...).
- ``confirmation_ts`` CLOSE time of the candle whose close made the object known;
                      the earliest moment it may be used. Nothing is visible before it.

Later state changes (mitigation, sweep, invalidation, expiry, ...) are
``Transition``s stamped with the CLOSE time of the candle that caused them.
The state of any object at time t is therefore a function of candles closed by t.
"""

from __future__ import annotations

from dataclasses import dataclass, field

BULLISH, BEARISH, NEUTRAL = "bullish", "bearish", "neutral"

# Statuses after which nothing changes any more.
TERMINAL = frozenset({"fully_mitigated", "expired", "invalidated", "swept", "broken", "superseded"})

# Statuses in which a zone/level is still "valid" (usable). Types not listed are always valid.
ALIVE = {
    "fvg": frozenset({"active", "partially_mitigated"}),
    "order_block": frozenset({"active", "mitigated"}),
    "liquidity_level": frozenset({"active"}),
    "liquidity_pool": frozenset({"active"}),
    "dealing_range": frozenset({"active"}),
}

# Types drawn as a single price (upper == lower).
LEVEL_TYPES = frozenset({"swing_high", "swing_low", "bos", "choch", "liquidity_level",
                         "liquidity_pool", "liquidity_sweep"})


def make_id(symbol: str, timeframe: str, *parts) -> str:
    """Deterministic object id built from timestamps (stable across re-runs and replays)."""
    return ":".join([symbol.replace("/", ""), timeframe, *map(str, parts)])


@dataclass(frozen=True, slots=True)
class Transition:
    ts: int                      # close time of the candle that caused the change
    status: str
    value: float | None = None   # e.g. mitigation percentage


@dataclass(slots=True)
class SMCObject:
    id: str
    type: str          # swing_high | swing_low | bos | choch | fvg | order_block | liquidity_level
    #                    | liquidity_pool | liquidity_sweep | dealing_range
    symbol: str
    timeframe: str
    direction: str     # bullish | bearish | neutral
    detection_ts: int
    confirmation_ts: int
    upper: float
    lower: float
    initial_status: str
    label: str | None = None
    transitions: list[Transition] = field(default_factory=list)
    meta: dict = field(default_factory=dict)
    anchor_index: int = -1   # internal: position in the analysed candle array (not serialised)
    confirm_index: int = -1  # internal

    @property
    def midpoint(self) -> float:
        return (self.upper + self.lower) / 2.0

    def status_at(self, t: int | None = None) -> str:
        status = self.initial_status
        for tr in self.transitions:
            if t is not None and tr.ts > t:
                break
            status = tr.status
        return status

    def value_at(self, t: int | None = None) -> float:
        """Last numeric transition value (e.g. mitigation %) known at t; 0.0 if none."""
        value = 0.0
        for tr in self.transitions:
            if t is not None and tr.ts > t:
                break
            if tr.value is not None:
                value = tr.value
        return value

    def valid_at(self, t: int | None = None) -> bool:
        alive = ALIVE.get(self.type)
        return True if alive is None else self.status_at(t) in alive

    def end_ts_at(self, t: int | None = None) -> int | None:
        """Close time of the terminal transition, if it happened by t."""
        for tr in self.transitions:
            if t is not None and tr.ts > t:
                break
            if tr.status in TERMINAL:
                return tr.ts
        return None

    def to_dict(self, t: int | None = None) -> dict:
        """Public, JSON-serialisable state as of t (default: everything known)."""
        known = [tr for tr in self.transitions if t is None or tr.ts <= t]
        out = {
            "id": self.id,
            "type": self.type,
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "direction": self.direction,
            "label": self.label,
            "detection_ts": self.detection_ts,
            "confirmation_ts": self.confirmation_ts,
            "upper": self.upper,
            "lower": self.lower,
            "midpoint": self.midpoint,
            "status": self.status_at(t),
            "valid": self.valid_at(t),
            "transitions": [{"ts": tr.ts, "status": tr.status, "value": tr.value} for tr in known],
            "meta": self.meta,
        }
        if self.type in LEVEL_TYPES:
            out["price_level"] = self.upper
        if self.type in ("fvg", "order_block"):
            out["mitigation_pct"] = self.value_at(t)
        return out
