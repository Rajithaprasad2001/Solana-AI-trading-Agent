"""C5: never predict on a candle that is still forming."""

import pandas as pd
import pytest

from ai.predictor import assert_candle_closed
from live_feed import drop_incomplete_candles

HOUR_MS = 3_600_000


def _candles(open_times_ms):
    return pd.DataFrame({"timestamp": open_times_ms, "Close": range(len(open_times_ms))})


def test_forming_candle_is_dropped():
    now = 10 * HOUR_MS + 30 * 60_000  # 10:30
    df = _candles([8 * HOUR_MS, 9 * HOUR_MS, 10 * HOUR_MS])  # 10:00 candle still open

    out = drop_incomplete_candles(df, HOUR_MS, now)

    assert out["timestamp"].tolist() == [8 * HOUR_MS, 9 * HOUR_MS]


def test_candle_closing_exactly_now_is_kept():
    now = 10 * HOUR_MS
    df = _candles([8 * HOUR_MS, 9 * HOUR_MS])  # 09:00 candle closes at 10:00

    out = drop_incomplete_candles(df, HOUR_MS, now)

    assert out["timestamp"].tolist() == [8 * HOUR_MS, 9 * HOUR_MS]


def _latest(ts):
    return pd.DataFrame({"datetime": [ts]})


def test_predictor_rejects_open_candle():
    with pytest.raises(ValueError, match="not closed"):
        assert_candle_closed(
            _latest("2026-01-01 10:00:00+00:00"),
            now=pd.Timestamp("2026-01-01 10:59:59", tz="UTC"),
        )


def test_predictor_accepts_closed_candle():
    assert_candle_closed(
        _latest("2026-01-01 10:00:00+00:00"),
        now=pd.Timestamp("2026-01-01 11:00:00", tz="UTC"),
    )


def test_predictor_requires_timestamp():
    with pytest.raises(ValueError, match="no datetime"):
        assert_candle_closed(pd.DataFrame({"close": [1.0]}))


def test_full_predict_refuses_forming_candle(synthetic_candles, tmp_path, monkeypatch):
    import ai.predictor as predictor
    import live_feed

    feature_file = tmp_path / "f.csv"
    monkeypatch.setattr(live_feed, "FEATURE_OUTPUT_FILE", str(feature_file))
    monkeypatch.setattr(predictor, "DATA_FILE", str(feature_file))
    live_feed.create_features(synthetic_candles.copy())

    still_open = synthetic_candles["Datetime"].iloc[-1] + pd.Timedelta(minutes=20)
    with pytest.raises(ValueError, match="not closed"):
        predictor.predict(now=still_open)
