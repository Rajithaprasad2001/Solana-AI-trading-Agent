"""Decision series on synthetic multi-timeframe data: non-repainting, leak detection, latest, service."""

import numpy as np
import pandas as pd
import pytest

from app.data.service import MarketDataService
from app.data.snapshot import SnapshotMarketData, SnapshotReadOnlyError, create_snapshot
from app.data.store import ParquetCandleStore
from app.features.schema import load_default_schema
from app.signals import SignalConfig, SignalEngine
from app.signals.history import build_context, decisions_frame, latest_decision, run_history
from app.signals.service import SignalService
from app.signals.verify import perturb_check, replay_check, sample_cuts
from tests.features.helpers import make_multi
from tests.signals.helpers import MODEL

HOUR = 3_600_000
SYMBOL = "SOL/USDT"
N, START_BAR = 1100, 400
# relaxed gates so that a random walk produces some BUY/SELL decisions to compare
LOOSE = dict(htf_min_agree=0, htf_max_oppose=2, min_confidence="low", technical_min_confirmations=2)


class RowMLStub:
    """Deterministic 'model': probabilities from the SAME candle's RSI only (causal)."""

    def __init__(self, leak: bool = False):
        self.leak = leak
        self.info = {**MODEL, "feature_schema_id": load_default_schema().id}

    def predict_frame(self, frame: pd.DataFrame) -> pd.DataFrame:
        rsi = frame["rsi_14"].to_numpy(dtype="float64")
        if self.leak:                        # uses the NEXT candle's RSI: look-ahead
            rsi = np.r_[rsi[1:], np.nan]
        ok = np.isfinite(rsi)
        buy = np.clip(0.15 + (rsi[ok] - 30) / 200, 0.05, 0.6)
        sell = np.clip(0.15 + (70 - rsi[ok]) / 200, 0.05, 0.6)
        return pd.DataFrame({"timestamp": frame["timestamp"].to_numpy()[ok], "p_sell": sell,
                             "p_hold": 1 - buy - sell, "p_buy": buy})


@pytest.fixture(scope="module")
def candles():
    base, ctx = make_multi(N, seed=11)
    return {"1h": base, **ctx}


@pytest.fixture(scope="module")
def eng():
    return SignalEngine(SignalConfig(ml_mode="veto", **LOOSE))


def start_ms(c):
    return int(c["1h"]["timestamp"].iloc[START_BAR])


def test_history_produces_decisions_for_every_candle(candles, eng):
    ctx = build_context(candles, SYMBOL, eng, ml_source=RowMLStub())
    decisions = run_history(ctx, eng, start_ms=start_ms(candles))
    df = decisions_frame(decisions)
    assert len(df) == N - START_BAR
    assert (df["as_of_ts"].diff().dropna() == HOUR).all()
    assert set(df["direction"].dropna()) <= {"BUY", "SELL", "HOLD"}
    assert (df["direction"].isin(["BUY", "SELL"])).sum() >= 3, "fixture must exercise actionable signals"
    # one signal per setup: no two actionable signals share a setup key
    keys = [d.signal.setup["key"] for d in decisions if d.signal and d.signal.is_actionable]
    assert len(keys) == len(set(keys))


@pytest.mark.parametrize("ml_mode", ["off", "veto"])
def test_replay_and_perturbation_do_not_change_past_decisions(candles, ml_mode):
    eng = SignalEngine(SignalConfig(ml_mode=ml_mode, **LOOSE))
    kw = dict(cuts=sample_cuts(N - START_BAR, 12, seed=1), ml_source=RowMLStub(), start_ms=start_ms(candles))
    r = replay_check(candles, SYMBOL, eng, **kw)
    p = perturb_check(candles, SYMBOL, eng, **kw)
    assert r["mismatches"] == 0 and p["mismatches"] == 0, (r, p)
    assert r["decisions_compared"] > 1000 and r["actionable_in_full"] >= 3


def test_harness_detects_a_leaky_model(candles, eng):
    kw = dict(cuts=sample_cuts(N - START_BAR, 6, seed=2), ml_source=RowMLStub(leak=True), start_ms=start_ms(candles))
    assert replay_check(candles, SYMBOL, eng, **kw)["mismatches"] > 0


def test_latest_decision_equals_the_full_history(candles, eng):
    ctx = build_context(candles, SYMBOL, eng, ml_source=RowMLStub())
    full = run_history(ctx, eng)
    last_close = int(candles["1h"]["timestamp"].iloc[-1]) + HOUR
    latest = latest_decision(ctx, eng, now_ms=last_close + 5 * 60_000)
    assert latest.to_dict() == full[-1].to_dict()
    stale = latest_decision(ctx, eng, now_ms=last_close + HOUR)          # the next candle is not cached
    assert stale.status == "unavailable" and stale.issues[0]["code"] == "missing_market_data"


def test_decisions_never_use_candles_after_as_of(candles, eng):
    T = int(candles["1h"]["timestamp"].iloc[800]) + HOUR
    ctx = build_context(candles, SYMBOL, eng, ml_source=RowMLStub(), as_of_ts=T)
    assert ctx.base.last_close_ts == T
    for tf, a in ctx.mtf.analyses.items():
        assert a.last_close_ts <= T, tf
    assert max(ctx.features) + HOUR <= T and max(ctx.ml_probs) + HOUR <= T


# ------------------------------------------------------------------ service

class Clock:
    name = "fake"

    def __init__(self, now):
        self.now = now

    def now_ms(self):
        return self.now


@pytest.fixture
def service_data(tmp_path, candles):
    store = ParquetCandleStore(tmp_path)
    for tf, df in candles.items():
        store.write(df, "fake", SYMBOL, tf, {"first_timestamp": int(df["timestamp"].iloc[0]),
                                             "last_timestamp": int(df["timestamp"].iloc[-1])})
    return MarketDataService(Clock(int(candles["1h"]["timestamp"].iloc[-1]) + HOUR + 60_000), store)


def test_service_on_a_snapshot_matches_direct_history(service_data, candles, eng):
    end = int(candles["1h"]["timestamp"].iloc[900]) + HOUR
    snap = SnapshotMarketData(service_data, create_snapshot(service_data, SYMBOL, ["1h", "4h", "1d"], end))
    svc = SignalService(snap, eng.config, ml_source=RowMLStub())
    got = svc.history(SYMBOL, start_ms=start_ms(candles))
    direct = run_history(build_context(candles, SYMBOL, eng, ml_source=RowMLStub(), as_of_ts=end), eng,
                         start_ms=start_ms(candles))
    strip = lambda d: {**d.to_dict(), "signal": None}  # noqa: E731  (provenance differs: snapshot id)
    assert [strip(d) for d in got] == [strip(d) for d in direct]
    assert [d.signal.direction if d.signal else None for d in got] == \
           [d.signal.direction if d.signal else None for d in direct]
    assert got[-1].as_of_ts == end
    assert got[-1].signal.inputs["snapshot_id"] == snap.snapshot.snapshot_id
    assert svc.latest(SYMBOL).as_of_ts == end
    with pytest.raises(SnapshotReadOnlyError):
        svc.latest(SYMBOL, refresh=True)


def test_service_latest_on_live_data(service_data, eng):
    svc = SignalService(service_data, eng.config, ml_source=RowMLStub())
    d = svc.latest(SYMBOL)
    assert d.status in ("evaluated", "unavailable")
    assert d.as_of_ts == int(service_data.get_candles(SYMBOL, "1h")["timestamp"].iloc[-1]) + HOUR
