import pandas as pd
import pytest

from app.data.service import MarketDataService, to_legacy_frame
from app.data.store import ParquetCandleStore, merge_candles
from app.data.validation import DataValidationError, candles_from_raw
from tests.data_service.fakes import HOUR, FakeSource, make_candle

DAY = 24 * HOUR
NOW = 1_000 * DAY + 30 * 60_000  # 30 min into a candle


@pytest.fixture
def store(tmp_path):
    return ParquetCandleStore(tmp_path / "cache")


def svc(source, store):
    return MarketDataService(source, store, default_backfill_days=10)


def test_backfill_paginates_and_drops_forming_candle(store):
    src = FakeSource(start_ms=0, now_ms=NOW, max_page_size=100)
    result = svc(src, store).backfill("SOL/USDT", "1h", days=10)

    assert result.total_rows == 10 * 24  # forming candle excluded
    assert result.incomplete_dropped == 1
    assert result.requests >= 3  # 241 candles / 100 per page
    df = store.read("fake", "SOL/USDT", "1h")
    assert df["timestamp"].iloc[-1] + HOUR <= NOW
    assert df["timestamp"].is_unique and df["timestamp"].is_monotonic_increasing


def test_incremental_update_fetches_only_new_candles(store):
    src = FakeSource(start_ms=0, now_ms=NOW)
    service = svc(src, store)
    service.backfill("SOL/USDT", "1h", days=10)
    last = store.read_metadata("fake", "SOL/USDT", "1h")["last_timestamp"]

    src.calls.clear()
    src.set_now(NOW + 3 * HOUR)
    result = service.update("SOL/USDT", "1h")

    assert src.calls[0]["since"] == last + HOUR  # no re-download
    assert result.rows_added == 3
    assert result.rows_fetched == 4  # 3 closed + 1 forming
    assert result.total_rows == 10 * 24 + 3


def test_update_with_nothing_new_does_not_rewrite(store):
    src = FakeSource(start_ms=0, now_ms=NOW)
    service = svc(src, store)
    service.backfill("SOL/USDT", "1h", days=10)
    path = store.path("fake", "SOL/USDT", "1h")
    mtime = path.stat().st_mtime_ns

    result = service.update("SOL/USDT", "1h")

    assert result.rows_added == 0
    assert path.stat().st_mtime_ns == mtime


def test_backfill_extends_history_backwards_without_refetching(store):
    src = FakeSource(start_ms=0, now_ms=NOW)
    service = svc(src, store)
    service.backfill("SOL/USDT", "1h", days=2)
    meta = store.read_metadata("fake", "SOL/USDT", "1h")

    src.calls.clear()
    result = service.backfill("SOL/USDT", "1h", days=5)

    assert result.total_rows == 5 * 24
    # every request is either older history or new candles, never the cached span
    for call in src.calls:
        assert call["since"] < meta["first_timestamp"] or call["since"] > meta["last_timestamp"]


def test_missing_candles_recorded_in_metadata(store):
    gap_start = NOW - 50 * HOUR - 30 * 60_000
    missing = {gap_start, gap_start + HOUR}
    src = FakeSource(start_ms=0, now_ms=NOW, missing=missing)
    result = svc(src, store).backfill("SOL/USDT", "1h", days=10)

    assert result.missing_candles == 2
    meta = store.read_metadata("fake", "SOL/USDT", "1h")
    assert meta["missing_candles"] == 2 and meta["gap_count"] == 1
    assert meta["largest_gap_candles"] == 2


def test_corrupted_exchange_data_is_never_stored(store):
    src = FakeSource(start_ms=0, now_ms=NOW)
    bad_ts = NOW - 5 * HOUR - 30 * 60_000
    bad = make_candle(bad_ts)
    bad[2] = bad[3] / 2  # high below low
    src.overrides[bad_ts] = bad

    with pytest.raises(DataValidationError):
        svc(src, store).backfill("SOL/USDT", "1h", days=10)
    assert not store.exists("fake", "SOL/USDT", "1h")


def test_metadata_contents(store):
    src = FakeSource(start_ms=0, now_ms=NOW)
    svc(src, store).backfill("SOL/USDT", "1h", days=1)
    meta = store.read_metadata("fake", "SOL/USDT", "1h")

    assert meta["symbol"] == "SOL/USDT"
    assert meta["timeframe"] == "1h"
    assert meta["source"] == "fake"
    assert meta["volume_unit"] == "base asset (SOL)"
    assert meta["schema_version"] == 1
    assert meta["rows"] == 24
    assert meta["last"].endswith("+00:00")


def test_get_candles_utc_and_limit(store):
    src = FakeSource(start_ms=0, now_ms=NOW)
    service = svc(src, store)
    service.backfill("SOL/USDT", "1h", days=1)

    df = service.get_candles("SOL/USDT", "1h", limit=5)

    assert len(df) == 5
    assert str(df["datetime"].dt.tz) == "UTC"


def test_get_latest_closed_refreshes(store):
    src = FakeSource(start_ms=0, now_ms=NOW)
    service = svc(src, store)
    service.backfill("SOL/USDT", "1h", days=1)
    src.set_now(NOW + 2 * HOUR)

    df = service.get_latest_closed("SOL/USDT", "1h", 3)

    assert df["timestamp"].iloc[-1] == (NOW // HOUR + 1) * HOUR


@pytest.mark.parametrize("timeframe, step", [("5m", 300_000), ("15m", 900_000), ("4h", 4 * HOUR), ("1d", DAY)])
def test_all_supported_timeframes(store, timeframe, step):
    src = FakeSource(start_ms=0, now_ms=NOW, step=step)
    result = svc(src, store).backfill("SOL/USDT", timeframe, days=3)
    df = store.read("fake", "SOL/USDT", timeframe)

    assert result.total_rows > 0
    assert (df["timestamp"] % step == 0).all()
    assert df["timestamp"].iloc[-1] + step <= NOW


def test_merge_newer_fetch_wins_and_reports_revision():
    old = candles_from_raw([make_candle(0), make_candle(HOUR)])
    revised = make_candle(HOUR)
    revised[5] = 999.0
    new = candles_from_raw([revised, make_candle(2 * HOUR)])

    merged, conflicts = merge_candles(old, new)

    assert merged["timestamp"].tolist() == [0, HOUR, 2 * HOUR]
    assert merged.loc[1, "volume"] == 999.0
    assert conflicts == [HOUR]


def test_legacy_frame_matches_live_feed_columns(store):
    src = FakeSource(start_ms=0, now_ms=NOW)
    service = svc(src, store)
    service.backfill("SOL/USDT", "1h", days=1)

    legacy = to_legacy_frame(service.get_candles("SOL/USDT", "1h"))

    assert list(legacy.columns) == ["Open", "High", "Low", "Close", "Volume", "Datetime"]


def test_live_feed_uses_service(store, monkeypatch, tmp_path):
    import live_feed

    src = FakeSource(start_ms=0, now_ms=NOW)
    monkeypatch.setattr(live_feed, "_SERVICE", svc(src, store))
    monkeypatch.setattr(live_feed, "RAW_OUTPUT_FILE", str(tmp_path / "raw.csv"))

    df = live_feed.get_market_data()

    assert len(df) == live_feed.CANDLE_LIMIT
    last_open = pd.Timestamp(df["Datetime"].iloc[-1]).value // 1_000_000
    assert last_open + HOUR <= NOW


def test_live_trading_cannot_be_enabled(monkeypatch):
    from app.config import Settings

    monkeypatch.setenv("LIVE_TRADING_ENABLED", "true")
    with pytest.raises(RuntimeError, match="not supported"):
        Settings()
