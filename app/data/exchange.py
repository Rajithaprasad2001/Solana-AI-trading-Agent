"""Exchange adapter. The only module that knows about ccxt.

Public market-data endpoints only: no API key is ever passed to ccxt, and no
order, balance or withdrawal method is exposed.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, Protocol

import ccxt

from app.core.logging import get_logger
from app.data.timeframes import timeframe_to_ms

log = get_logger(__name__)

RawCandle = list  # [timestamp_ms, open, high, low, close, volume]


class MarketDataUnavailable(RuntimeError):
    """Exchange could not be reached after all retries."""


class OHLCVSource(Protocol):
    """What the data service needs from an exchange."""

    name: str
    max_page_size: int

    def fetch_ohlcv(
        self, symbol: str, timeframe: str, since_ms: int | None, limit: int
    ) -> list[RawCandle]: ...

    def now_ms(self) -> int: ...


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 5
    base_delay_s: float = 1.0
    max_delay_s: float = 30.0
    rate_limit_min_delay_s: float = 5.0

    def delay(self, attempt: int, rate_limited: bool) -> float:
        backoff = min(self.max_delay_s, self.base_delay_s * 2 ** (attempt - 1))
        if rate_limited:
            backoff = max(backoff, self.rate_limit_min_delay_s)
        return backoff


class CcxtExchangeSource:
    """ccxt-backed OHLCV source with retry/backoff.

    Retries transient failures (ccxt.NetworkError: timeouts, exchange
    unavailable, rate limit / DDoS protection). Fails fast on everything
    else (bad symbol, bad request), since retrying cannot fix those.
    """

    max_page_size = 1000  # Binance klines limit

    def __init__(
        self,
        exchange_id: str = "binance",
        retry: RetryPolicy | None = None,
        sleep: Callable[[float], None] = time.sleep,
        exchange: object | None = None,
    ) -> None:
        self.name = exchange_id
        self._retry = retry or RetryPolicy()
        self._sleep = sleep
        # enableRateLimit makes ccxt space requests per the exchange's limits.
        self._exchange = exchange or getattr(ccxt, exchange_id)(
            {"enableRateLimit": True}
        )

    def fetch_ohlcv(
        self, symbol: str, timeframe: str, since_ms: int | None, limit: int
    ) -> list[RawCandle]:
        timeframe_to_ms(timeframe)  # reject unsupported timeframes early
        return self._call(
            "fetch_ohlcv",
            lambda: self._exchange.fetch_ohlcv(
                symbol, timeframe=timeframe, since=since_ms, limit=limit
            ),
            symbol=symbol,
            timeframe=timeframe,
        )

    def now_ms(self) -> int:
        return int(time.time() * 1000)

    def fetch_last_price(self, symbol: str) -> float | None:
        """Last traded price from the PUBLIC ticker endpoint (monitoring display only, never execution)."""
        ticker = self._call("fetch_ticker", lambda: self._exchange.fetch_ticker(symbol), symbol=symbol)
        last = ticker.get("last") if isinstance(ticker, dict) else None
        return float(last) if last is not None else None

    def _call(self, op: str, fn: Callable[[], object], **context):
        attempts = self._retry.max_attempts
        for attempt in range(1, attempts + 1):
            try:
                return fn()
            except ccxt.NetworkError as exc:  # timeouts, unavailable, rate limit, DDoS
                rate_limited = isinstance(exc, (ccxt.RateLimitExceeded, ccxt.DDoSProtection))
                if attempt == attempts:
                    log.error(
                        "exchange.request_failed",
                        extra={"op": op, "attempts": attempt, "error": type(exc).__name__, **context},
                    )
                    raise MarketDataUnavailable(
                        f"{self.name} {op} failed after {attempt} attempts: {exc}"
                    ) from exc
                delay = self._retry.delay(attempt, rate_limited)
                log.warning(
                    "exchange.retry",
                    extra={
                        "op": op,
                        "attempt": attempt,
                        "delay_s": delay,
                        "rate_limited": rate_limited,
                        "error": type(exc).__name__,
                        **context,
                    },
                )
                self._sleep(delay)
        raise AssertionError("unreachable")
