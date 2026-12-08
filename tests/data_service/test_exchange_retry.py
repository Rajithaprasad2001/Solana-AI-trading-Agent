"""Retry/backoff behaviour of the ccxt adapter, using a mocked exchange."""

import ccxt
import pytest

from app.data.exchange import CcxtExchangeSource, MarketDataUnavailable, RetryPolicy


class FlakyExchange:
    def __init__(self, failures):
        self.failures = list(failures)
        self.calls = 0

    def fetch_ohlcv(self, symbol, timeframe, since, limit):
        self.calls += 1
        if self.failures:
            raise self.failures.pop(0)
        return [[0, 1.0, 1.0, 1.0, 1.0, 0.0]]


def source(exchange, sleeps, attempts=5):
    return CcxtExchangeSource(
        "binance",
        retry=RetryPolicy(max_attempts=attempts, base_delay_s=1, max_delay_s=8, rate_limit_min_delay_s=5),
        sleep=sleeps.append,
        exchange=exchange,
    )


def test_recovers_after_transient_errors():
    ex = FlakyExchange([ccxt.RequestTimeout("t"), ccxt.ExchangeNotAvailable("down")])
    sleeps = []
    assert source(ex, sleeps).fetch_ohlcv("SOL/USDT", "1h", None, 10)
    assert ex.calls == 3
    assert sleeps == [1, 2]  # exponential backoff


def test_rate_limit_waits_longer():
    ex = FlakyExchange([ccxt.RateLimitExceeded("429")])
    sleeps = []
    source(ex, sleeps).fetch_ohlcv("SOL/USDT", "1h", None, 10)
    assert sleeps == [5]


def test_backoff_is_capped():
    ex = FlakyExchange([ccxt.NetworkError("x")] * 5)
    sleeps = []
    source(ex, sleeps, attempts=6).fetch_ohlcv("SOL/USDT", "1h", None, 10)
    assert sleeps == [1, 2, 4, 8, 8]


def test_gives_up_after_max_attempts():
    ex = FlakyExchange([ccxt.NetworkError("x")] * 10)
    sleeps = []
    with pytest.raises(MarketDataUnavailable):
        source(ex, sleeps, attempts=3).fetch_ohlcv("SOL/USDT", "1h", None, 10)
    assert ex.calls == 3 and len(sleeps) == 2


def test_non_transient_errors_fail_fast():
    ex = FlakyExchange([ccxt.BadSymbol("nope")])
    sleeps = []
    with pytest.raises(ccxt.BadSymbol):
        source(ex, sleeps).fetch_ohlcv("XXX/YYY", "1h", None, 10)
    assert ex.calls == 1 and sleeps == []


def test_unsupported_timeframe_rejected_before_request():
    ex = FlakyExchange([])
    with pytest.raises(ValueError):
        source(ex, []).fetch_ohlcv("SOL/USDT", "1w", None, 10)
    assert ex.calls == 0


def test_no_credentials_configured():
    real = CcxtExchangeSource("binance")
    assert not real._exchange.apiKey and not real._exchange.secret


def test_ddos_protection_also_waits_longer():
    ex = FlakyExchange([ccxt.DDoSProtection("418")])
    sleeps = []
    source(ex, sleeps).fetch_ohlcv("SOL/USDT", "1h", None, 10)
    assert sleeps == [5]
