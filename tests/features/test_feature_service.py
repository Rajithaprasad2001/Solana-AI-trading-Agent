"""Integration: data service (fake exchange) -> feature service."""

import numpy as np
import pytest

from app.data.service import MarketDataService
from app.data.store import ParquetCandleStore
from app.features import FeatureUnavailableError, load_default_schema
from app.features.service import FeatureService
from tests.data_service.fakes import HOUR, FakeSource

DAY = 24 * HOUR


class MultiTFSource:
    """One fake per timeframe, sharing a clock."""

    name = "fake"
    max_page_size = 1000

    def __init__(self, now):
        self.now = now
        self.steps = {"1h": HOUR, "4h": 4 * HOUR, "1d": DAY}
        self.calls = []

    def now_ms(self):
        return self.now

    def fetch_ohlcv(self, symbol, timeframe, since_ms, limit):
        self.calls.append((timeframe, since_ms, limit))
        src = FakeSource(start_ms=0, now_ms=self.now, step=self.steps[timeframe], max_page_size=limit)
        return src.fetch_ohlcv(symbol, timeframe, since_ms, limit)


@pytest.fixture
def setup(tmp_path):
    now = 2000 * DAY + 20 * 60_000
    src = MultiTFSource(now)
    data = MarketDataService(src, ParquetCandleStore(tmp_path), default_backfill_days=400)
    return src, data, FeatureService(data, load_default_schema())


def test_latest_uses_latest_closed_candle(setup):
    src, data, fs = setup
    latest = fs.latest("SOL/USDT")
    assert latest.candle_open_ms == (src.now // HOUR) * HOUR - HOUR
    assert latest.X.shape == (1, 47)
    assert np.isfinite(latest.X.to_numpy()).all()
    assert list(latest.X.columns) == fs.schema.feature_order
    assert len(latest.frame) == fs.schema.min_history("1h")  # only the needed window


def test_latest_matches_dataset_row(setup):
    src, data, fs = setup
    latest = fs.latest("SOL/USDT")
    ds = fs.build_dataset("SOL/USDT")
    row = ds[ds["timestamp"] == latest.candle_open_ms][fs.schema.feature_order]
    diff = np.abs(row.to_numpy() - latest.X.to_numpy())
    assert diff.max() < 2e-2


def test_stale_cache_is_rejected(setup):
    src, data, fs = setup
    fs.latest("SOL/USDT")
    src.now += 5 * HOUR
    with pytest.raises(FeatureUnavailableError, match="expected"):
        fs.latest("SOL/USDT", refresh=False)
    assert fs.latest("SOL/USDT", refresh=True).candle_open_ms == (src.now // HOUR) * HOUR - HOUR
