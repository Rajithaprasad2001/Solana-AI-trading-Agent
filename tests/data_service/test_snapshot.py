"""Data snapshots: explicit UTC bounds, closed-candle boundary, fingerprints, read-only views."""

import json

import numpy as np
import pandas as pd
import pytest

from app.data.service import MarketDataService
from app.data.snapshot import (
    DataSnapshot,
    SnapshotError,
    SnapshotMarketData,
    SnapshotMismatchError,
    SnapshotReadOnlyError,
    bound_candles,
    candles_fingerprint,
    create_snapshot,
    iso_utc,
    load_snapshot,
    parse_utc,
)
from app.data.store import ParquetCandleStore
from app.features.service import FeatureService
from tests.data_service.fakes import HOUR, FakeSource

START = 1_735_689_600_000          # 2025-01-01T00:00Z
SYMBOL = "SOL/USDT"


@pytest.fixture
def svc(tmp_path):
    src = FakeSource(START, START + 300 * HOUR + 1_000)
    service = MarketDataService(src, ParquetCandleStore(tmp_path))
    service.backfill(SYMBOL, "1h", days=1)                 # fills from 1 day before "now"
    service.backfill(SYMBOL, "1h", days=20)                # 300 hours -> whole range from START
    return service


# ------------------------------------------------------------------ times

def test_parse_utc_accepts_explicit_utc_only():
    assert parse_utc("2026-12-07T18:00:00Z") == 1_796_666_400_000
    assert parse_utc("2026-12-07T18:00:00+00:00") == 1_796_666_400_000
    assert parse_utc(1_796_666_400_000) == parse_utc("1796666400000") == 1_796_666_400_000
    for bad in ("2026-12-07T18:00:00", "2026-12-07", "2026-12-07T23:30:00+05:30", "yesterday", True, 1.5):
        with pytest.raises(ValueError):
            parse_utc(bad)
    assert iso_utc(1_796_666_400_000) == "2026-12-07T18:00:00Z"


# --------------------------------------------------------------- boundary

def test_boundary_keeps_only_candles_closed_by_end():
    ts = START + np.arange(0, 6) * 4 * HOUR          # 4h candles 00, 04, ..., 20
    df = pd.DataFrame({"timestamp": ts, "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0})
    end = START + 18 * HOUR                             # 16:00 candle closes at 20:00 -> still forming
    assert bound_candles(df, "4h", end)["timestamp"].tolist() == list(ts[:4])
    assert bound_candles(df, "4h", START + 20 * HOUR)["timestamp"].tolist() == list(ts[:5])
    assert bound_candles(df, "4h", end, start_ms=START + 4 * HOUR)["timestamp"].tolist() == list(ts[1:4])


def test_fingerprint_is_canonical_and_sensitive():
    df = pd.DataFrame({"timestamp": START + HOUR * np.arange(5), "open": [1.0, 2, 3, 4, 5],
                       "high": 6.0, "low": 0.5, "close": [1.0, 2, 3, 4, 5], "volume": 10.0})
    fp = candles_fingerprint(df)
    assert fp == candles_fingerprint(df[["volume", "close", "low", "high", "open", "timestamp"]].copy())
    changed = df.copy()
    changed.loc[2, "close"] = 3.0000000001
    assert candles_fingerprint(changed) != fp
    assert candles_fingerprint(df.iloc[:4]) != fp
    with pytest.raises(SnapshotError):
        candles_fingerprint(df.iloc[::-1])


# --------------------------------------------------------------- snapshots

def test_create_snapshot_records_bounds_and_is_deterministic(svc):
    end = START + 200 * HOUR
    a = create_snapshot(svc, SYMBOL, ["1h"], end)
    b = create_snapshot(svc, SYMBOL, ["1h"], end)
    s = a.slice("1h")
    assert (s.rows, s.first_open_ms, s.last_open_ms, s.last_close_ms) == (200, START, end - HOUR, end)
    assert a.fingerprint == b.fingerprint and a.snapshot_id == b.snapshot_id
    assert a.snapshot_id.startswith("SOLUSDT-20250109T080000Z-")
    assert create_snapshot(svc, SYMBOL, ["1h"], end + HOUR).fingerprint != a.fingerprint


def test_snapshot_refuses_future_end_and_uncovered_cache(svc):
    now = svc.source.now_ms()
    with pytest.raises(SnapshotError, match="future"):
        create_snapshot(svc, SYMBOL, ["1h"], now + HOUR)
    svc.source.set_now(now + 10 * HOUR)               # time passes, cache not updated
    with pytest.raises(SnapshotError, match="update the cache"):
        create_snapshot(svc, SYMBOL, ["1h"], now + 5 * HOUR)
    with pytest.raises(SnapshotError, match="no 4h candles"):
        create_snapshot(svc, SYMBOL, ["4h"], now)


def test_snapshot_survives_cache_growth_and_older_backfill(svc, tmp_path):
    end = START + 200 * HOUR
    snap = create_snapshot(svc, SYMBOL, ["1h"], end)
    before = SnapshotMarketData(svc, snap).get_candles(SYMBOL, "1h")

    svc.source.set_now(svc.source.now_ms() + 100 * HOUR)     # newer candles arrive
    svc.update(SYMBOL, "1h")
    svc.source.start_ms = START - 50 * HOUR                  # and older history becomes available
    svc.backfill(SYMBOL, "1h", days=30)
    assert svc.get_candles(SYMBOL, "1h")["timestamp"].iloc[0] < START
    assert svc.get_candles(SYMBOL, "1h")["timestamp"].iloc[-1] > end

    after = SnapshotMarketData(svc, snap).get_candles(SYMBOL, "1h")
    pd.testing.assert_frame_equal(before, after)


def test_snapshot_detects_revised_candles(svc):
    snap = create_snapshot(svc, SYMBOL, ["1h"], START + 200 * HOUR)
    df = svc.store.read("fake", SYMBOL, "1h")
    df.loc[10, "close"] = df.loc[10, "close"] * 1.0001
    df.loc[10, "high"] = max(df.loc[10, "high"], df.loc[10, "close"])
    svc.store.write(df, "fake", SYMBOL, "1h", svc.store.read_metadata("fake", SYMBOL, "1h"))
    with pytest.raises(SnapshotMismatchError, match="1h"):
        SnapshotMarketData(svc, snap)


def test_snapshot_view_is_read_only_and_bounded(svc):
    end = START + 200 * HOUR
    view = SnapshotMarketData(svc, create_snapshot(svc, SYMBOL, ["1h"], end))
    assert view.source.now_ms() == end
    got = view.get_candles(SYMBOL, "1h")
    assert int(got["timestamp"].max()) + HOUR <= end and "datetime" in got
    assert len(view.get_candles(SYMBOL, "1h", limit=5)) == 5
    assert view.get_candles(SYMBOL, "1h", end_ms=START + 3 * HOUR)["timestamp"].tolist() == [START, START + HOUR, START + 2 * HOUR]
    for call in (lambda: view.update(SYMBOL, "1h"), lambda: view.backfill(SYMBOL, "1h"),
                 lambda: view.get_latest_closed(SYMBOL, "1h", 5), lambda: view.source.fetch_ohlcv(SYMBOL, "1h", 0, 1)):
        with pytest.raises(SnapshotReadOnlyError):
            call()
    with pytest.raises(SnapshotError):
        view.get_candles("BTC/USDT", "1h")
    with pytest.raises(SnapshotError):
        view.get_candles(SYMBOL, "4h")
    assert view.info(SYMBOL, "1h")["last_timestamp"] == end - HOUR


def test_feature_service_on_a_snapshot_never_sees_later_candles(svc):
    end = START + 200 * HOUR
    view = SnapshotMarketData(svc, create_snapshot(svc, SYMBOL, ["1h"], end))
    features = FeatureService(view)
    with pytest.raises(SnapshotReadOnlyError):
        features.build_dataset(SYMBOL, refresh=True)
    # the "latest closed candle" seen through a snapshot is the last one closed by its end
    from app.data.timeframes import timeframe_to_ms
    assert (view.source.now_ms() // timeframe_to_ms("1h")) * timeframe_to_ms("1h") - HOUR == end - HOUR


def test_manifest_round_trip_and_no_overwrite(svc, tmp_path):
    snap = create_snapshot(svc, SYMBOL, ["1h"], START + 200 * HOUR, name="t", notes="n")
    path = snap.save(tmp_path / "snaps" / "t.json")
    loaded = load_snapshot(path)
    assert loaded.fingerprint == snap.fingerprint and loaded.to_dict() == snap.to_dict()
    assert snap.save(path) == path                                   # identical: kept
    other = create_snapshot(svc, SYMBOL, ["1h"], START + 150 * HOUR)
    with pytest.raises(FileExistsError):
        other.save(path)
    d = json.loads(path.read_text())
    d["timeframes"]["1h"]["rows"] = 199                              # tampered manifest
    with pytest.raises(SnapshotError, match="inconsistent"):
        DataSnapshot.from_dict(d)
