"""Supported candle timeframes. All are aligned to the UTC epoch grid."""

from __future__ import annotations

MINUTE_MS = 60_000

SUPPORTED_TIMEFRAMES: dict[str, int] = {
    "5m": 5 * MINUTE_MS,
    "15m": 15 * MINUTE_MS,
    "1h": 60 * MINUTE_MS,
    "4h": 240 * MINUTE_MS,
    "1d": 1440 * MINUTE_MS,
}


def timeframe_to_ms(timeframe: str) -> int:
    try:
        return SUPPORTED_TIMEFRAMES[timeframe]
    except KeyError:
        raise ValueError(
            f"Unsupported timeframe {timeframe!r}; "
            f"supported: {sorted(SUPPORTED_TIMEFRAMES, key=SUPPORTED_TIMEFRAMES.get)}"
        ) from None


def floor_to_timeframe(ms: int, timeframe: str) -> int:
    step = timeframe_to_ms(timeframe)
    return (ms // step) * step
