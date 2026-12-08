"""SMCConfig validation/identity and SMCService wiring (offline: fake source + temp cache)."""

import pytest

from app.data.service import MarketDataService
from app.data.store import ParquetCandleStore
from app.data.timeframes import timeframe_to_ms
from app.smc import ENGINE_VERSION, SMCConfig, SMCEngine
from app.smc.service import SMCDataUnavailable, SMCService
from tests.data_service.fakes import FakeSource
from tests.features.helpers import T0, make_candles, resample

H = 3_600_000


# ------------------------------------------------------------------ config

@pytest.mark.parametrize("bad", [
    {"swing_left": 0}, {"break_mode": "body"}, {"fvg_mitigation_source": "mid"}, {"ob_zone": "wick"},
    {"fvg_min_size_atr": -1}, {"pd_equilibrium_band": 0.5}, {"fvg_max_age_bars": 0}, {"atr_warmup_tolerance": 1},
])
def test_invalid_config_rejected(bad):
    with pytest.raises(ValueError, match="SMCConfig"):
        SMCConfig(**bad)


def test_config_id_is_deterministic_and_parameter_sensitive():
    assert SMCConfig().id == SMCConfig().id
    assert SMCConfig(swing_left=3).id != SMCConfig().id
    assert len(SMCConfig().id) == 12
    assert SMCConfig(**SMCConfig(swing_right=4).to_dict()) == SMCConfig(swing_right=4)
    assert ENGINE_VERSION.startswith("smc@")


def test_engine_drops_candles_not_closed_by_now():
    df = make_candles(300, "1h", seed=1)
    now = int(df["timestamp"].iloc[-1]) + H // 2        # last candle still forming
    a = SMCEngine().analyze(df, symbol="SOL/USDT", timeframe="1h", now_ms=now)
    assert a.bars.n == 299 and a.last_close_ts <= now


# ----------------------------------------------------------------- service

@pytest.fixture
def setup(tmp_path):
    """Cache with 1h/4h/1d candles for 90 days; 'now' is 2.5 hours into a 4h candle."""
    base = make_candles(24 * 90, "1h", seed=8)
    frames = {"1h": base, "4h": resample(base, "1h", "4h"), "1d": resample(base, "1h", "1d")}
    store = ParquetCandleStore(tmp_path / "cache")
    for tf, df in frames.items():
        store.write(df, "fake", "SOL/USDT", tf, {"rows": len(df), "first_timestamp": int(df.timestamp.iloc[0]),
                                                 "last_timestamp": int(df.timestamp.iloc[-1])})
    now = T0 + (24 * 80 + 2) * H + H // 2                 # day 80, 02:30 UTC
    source = FakeSource(start_ms=T0, now_ms=now)
    return SMCService(MarketDataService(source, store)), frames, now


def test_service_uses_only_candles_closed_by_now(setup):
    service, _, now = setup
    mtf = service.multi("SOL/USDT", "1h", ["4h", "1d"])
    for tf, a in mtf.analyses.items():
        step = timeframe_to_ms(tf)
        assert a.last_close_ts <= now < a.last_close_ts + step, tf    # the latest CLOSED candle, not the open one


def test_report_is_analysis_only_and_point_in_time(setup):
    service, frames, now = setup
    rep = service.report("SOL/USDT", "1h", ["4h", "1d"])
    assert rep["analysis_only"] is True and rep["orders_created"] == 0
    assert rep["as_of_ts"] == now - H // 2 and rep["data_stale"] is False
    assert rep["data"]["4h"]["last_close_ts"] <= rep["as_of_ts"]
    assert set(rep["alignment"]["higher"]) == {"4h", "1d"}

    # same view as running the engine directly on the candles closed by now
    closed = frames["1h"][frames["1h"].timestamp + H <= now]
    direct = SMCEngine().analyze(closed, symbol="SOL/USDT", timeframe="1h").as_of(rep["as_of_ts"])
    assert service.analyze("SOL/USDT", "1h").as_of(rep["as_of_ts"]).to_dict() == direct.to_dict()
    structure = next(f for f in rep["factors"] if f["name"] == "structure")
    assert structure["direction"] == (direct.trend or "neutral")


def test_historical_as_of_and_staleness(setup):
    service, _, now = setup
    t = T0 + 24 * 50 * H + 90 * 60_000                      # day 50, 01:30
    rep = service.report("SOL/USDT", "1h", ["4h"], as_of=t)
    assert rep["as_of_ts"] == t - 30 * 60_000               # last 1h close before t
    assert rep["data"]["4h"]["last_close_ts"] <= t
    stale = SMCService(MarketDataService(FakeSource(start_ms=T0, now_ms=now + 10 * 24 * H), service.data.store))
    assert stale.report("SOL/USDT", "1h", [])["data_stale"] is True


def test_chart_and_missing_timeframe(setup):
    service, _, _ = setup
    out = service.chart("SOL/USDT", "4h", since_ts=T0 + 24 * 70 * H)
    assert out["timeframe"] == "4h" and out["objects"]
    assert all(o["end_ts"] >= T0 + 24 * 70 * H for o in out["objects"])
    with pytest.raises(SMCDataUnavailable, match="backfill"):
        service.analyze("SOL/USDT", "15m")


def test_service_accepts_1D_alias(setup):
    service, _, _ = setup
    assert service.analyze("SOL/USDT", "1D").timeframe == "1d"
