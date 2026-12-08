"""SMC on live Binance public candles. Excluded by default; run with:  pytest -m network"""

import pytest

from app.data import CcxtExchangeSource, MarketDataService, ParquetCandleStore
from app.data.timeframes import timeframe_to_ms
from app.smc.service import SMCService
from app.smc.verify import replay_check, sample_cuts

pytestmark = pytest.mark.network


@pytest.fixture(scope="module")
def service(tmp_path_factory):
    data = MarketDataService(CcxtExchangeSource("binance"), ParquetCandleStore(tmp_path_factory.mktemp("smc")))
    for tf, days in (("15m", 5), ("1h", 30), ("4h", 90), ("1d", 300)):
        data.backfill("SOL/USDT", tf, days=days)
    return SMCService(data)


def test_live_report_uses_latest_closed_candles_only(service):
    rep = service.report("SOL/USDT", "1h", ["4h", "1d"])
    now = service.data.source.now_ms()
    assert rep["analysis_only"] is True and rep["orders_created"] == 0
    for tf, d in rep["data"].items():
        step = timeframe_to_ms(tf)
        assert d["last_close_ts"] <= now, tf                 # never a forming candle
        assert now - d["last_close_ts"] < 2 * step, tf       # and the most recent closed one
    assert rep["data_stale"] is False
    assert {f["name"] for f in rep["factors"]} == {"structure", "break", "fvg", "order_block", "liquidity_sweep",
                                                    "premium_discount", "htf_alignment"}


def test_live_chart_and_replay(service):
    chart = service.chart("SOL/USDT", "15m")
    assert chart["objects"]
    candles, _ = service.candles("SOL/USDT", "15m")
    res = replay_check(candles, symbol="SOL/USDT", timeframe="15m", config=service.config,
                       cuts=sample_cuts(len(candles), 25, seed=4))
    assert res["mismatches"] == 0, res
