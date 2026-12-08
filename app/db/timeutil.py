"""Exact conversion between Phase 9 epoch milliseconds and timezone-aware UTC datetimes (no float math)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MS = timedelta(milliseconds=1)


def ms_to_dt(ms: int | None) -> datetime | None:
    if ms is None:
        return None
    if isinstance(ms, bool) or not isinstance(ms, int):
        raise TypeError(f"epoch milliseconds must be an int, got {type(ms).__name__}")
    return EPOCH + timedelta(milliseconds=ms)


def dt_to_ms(dt: datetime | None) -> int | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        raise ValueError("naive datetime: every stored time is timezone-aware UTC")
    delta = dt.astimezone(timezone.utc) - EPOCH
    if delta % _MS:
        raise ValueError(f"{dt.isoformat()} has sub-millisecond precision")
    return delta // _MS


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


__all__ = ["EPOCH", "dt_to_ms", "ms_to_dt", "utcnow"]
