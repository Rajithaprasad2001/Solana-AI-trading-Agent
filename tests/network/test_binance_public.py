"""Live Binance checks. Excluded by default; run with:  pytest -m network"""

import pytest

from app.data import CcxtExchangeSource, MarketDataService, ParquetCandleStore

pytestmark = pytest.mark.network


@pytest.mark.parametrize("timeframe", ["5m", "15m", "1h", "4h", "1d"])
def test_binance_closed_candles(tmp_path, timeframe):
    service = MarketDataService(
        CcxtExchangeSource("binance"), ParquetCandleStore(tmp_path), default_backfill_days=3
    )
    result = service.backfill("SOL/USDT", timeframe, days=3)
    df = service.get_candles("SOL/USDT", timeframe)

    assert result.total_rows > 0
    assert result.incomplete_dropped <= 1
    assert df["timestamp"].is_unique
