"""Signal engine on live Binance public candles (ML off: model files are not part of the repo).
Excluded by default; run with:  pytest -m network"""

import pytest

from app.data import CcxtExchangeSource, MarketDataService, ParquetCandleStore
from app.data.timeframes import timeframe_to_ms
from app.signals import SignalConfig
from app.signals.history import required_timeframes
from app.signals.service import SignalService
from app.signals.verify import replay_check, sample_cuts

pytestmark = pytest.mark.network


@pytest.fixture(scope="module")
def service(tmp_path_factory):
    data = MarketDataService(CcxtExchangeSource("binance"), ParquetCandleStore(tmp_path_factory.mktemp("sig")))
    for tf, days in (("1h", 60), ("4h", 200), ("1d", 400)):
        data.backfill("SOL/USDT", tf, days=days)
    return SignalService(data, SignalConfig(ml_mode="off"))


def test_live_decision_is_for_the_latest_closed_candle(service):
    d = service.latest("SOL/USDT")
    now = service.data.source.now_ms()
    step = timeframe_to_ms("1h")
    assert d.as_of_ts <= now < d.as_of_ts + step            # latest closed candle, never the forming one
    assert d.status == "evaluated", d.issues
    assert d.signal.executable is False
    assert d.signal.direction in ("BUY", "SELL", "HOLD")


def test_live_replay(service):
    candles = {tf: service.data.get_candles("SOL/USDT", tf) for tf in required_timeframes(service.config, service.schema)}
    start = int(candles["1h"]["timestamp"].iloc[-120])
    res = replay_check(candles, "SOL/USDT", service.engine, cuts=sample_cuts(120, 6, seed=3), schema=service.schema,
                       start_ms=start)
    assert res["mismatches"] == 0, res
