import numpy as np
import pandas as pd
import pytest

from app.data.validation import (
    DataValidationError,
    candles_from_raw,
    find_gaps,
    validate_candles,
)
from tests.data_service.fakes import HOUR, make_candle


def frame(timestamps):
    return candles_from_raw([make_candle(t) for t in timestamps])


def test_clean_candles_pass_unchanged():
    df = frame([0, HOUR, 2 * HOUR])
    out, report = validate_candles(df, "1h")
    assert out["timestamp"].tolist() == [0, HOUR, 2 * HOUR]
    assert report.rows_out == 3 and report.missing_candles == 0


def test_unsorted_input_is_sorted():
    out, _ = validate_candles(frame([2 * HOUR, 0, HOUR]), "1h")
    assert out["timestamp"].tolist() == [0, HOUR, 2 * HOUR]


# ---------------------------------------------------------------- incomplete

def test_incomplete_candle_dropped_and_counted():
    df = frame([0, HOUR, 2 * HOUR])
    out, report = validate_candles(df, "1h", now_ms=2 * HOUR + 59 * 60_000)
    assert out["timestamp"].tolist() == [0, HOUR]
    assert report.incomplete_dropped == 1


def test_candle_closing_exactly_now_kept():
    out, report = validate_candles(frame([0, HOUR]), "1h", now_ms=2 * HOUR)
    assert len(out) == 2 and report.incomplete_dropped == 0


# ------------------------------------------------------------------- missing

def test_missing_candles_reported_not_filled():
    df = frame([0, HOUR, 4 * HOUR, 5 * HOUR, 7 * HOUR])
    out, report = validate_candles(df, "1h")
    assert len(out) == 5  # nothing invented
    assert [(g.first_missing_ms, g.last_missing_ms, g.missing) for g in report.gaps] == [
        (2 * HOUR, 3 * HOUR, 2),
        (6 * HOUR, 6 * HOUR, 1),
    ]
    assert report.missing_candles == 3


def test_find_gaps_other_timeframe():
    step = 4 * HOUR
    gaps = find_gaps(np.array([0, step, 4 * step]), "4h")
    assert [(g.missing) for g in gaps] == [2]


# ---------------------------------------------------------------- duplicates

def test_identical_duplicates_dropped():
    df = frame([0, HOUR, HOUR, 2 * HOUR])
    out, report = validate_candles(df, "1h")
    assert out["timestamp"].tolist() == [0, HOUR, 2 * HOUR]
    assert report.duplicates_dropped == 1


def test_conflicting_duplicates_rejected():
    rows = [make_candle(0), make_candle(HOUR)]
    clash = make_candle(HOUR)
    clash[4] = clash[4] * 1.0001  # different close, still valid OHLC
    clash[2] = max(clash[2], clash[4])
    rows.append(clash)
    with pytest.raises(DataValidationError, match="conflicting"):
        validate_candles(candles_from_raw(rows), "1h")


# --------------------------------------------------------------- invalid OHLC

def _corrupt(index, value):
    row = make_candle(HOUR)
    row[index] = value
    return candles_from_raw([make_candle(0), row])


@pytest.mark.parametrize(
    "index, value, reason",
    [
        (2, 1.0, "high_below_open_close"),     # high below open/close
        (3, 10_000.0, "low_above_open_close"),  # low above open/close
        (1, 0.0, "non_positive_price"),
        (4, -5.0, "non_positive_price"),
        (5, -1.0, "negative_volume"),
        (4, float("nan"), "non_finite"),
        (2, float("inf"), "non_finite"),
    ],
)
def test_invalid_ohlc_rejected(index, value, reason):
    with pytest.raises(DataValidationError) as err:
        validate_candles(_corrupt(index, value), "1h")
    assert reason in {issue["reason"] for issue in err.value.issues}


def test_off_grid_timestamp_rejected():
    df = candles_from_raw([make_candle(0), make_candle(HOUR + 1)])
    with pytest.raises(DataValidationError) as err:
        validate_candles(df, "1h")
    assert {i["reason"] for i in err.value.issues} == {"timestamp_off_grid"}


def test_non_numeric_value_rejected():
    row = make_candle(HOUR)
    row[4] = "abc"
    with pytest.raises(DataValidationError):
        validate_candles(candles_from_raw([make_candle(0), row]), "1h")


def test_validation_failure_is_logged(caplog):
    with caplog.at_level("ERROR"), pytest.raises(DataValidationError):
        validate_candles(_corrupt(5, -1.0), "1h", symbol="SOL/USDT")
    assert any(r.getMessage() == "candles.invalid" for r in caplog.records)


def test_bad_row_shape_rejected():
    with pytest.raises(DataValidationError):
        candles_from_raw([[0, 1, 2, 3]])


def test_unsupported_timeframe():
    with pytest.raises(ValueError, match="Unsupported timeframe"):
        validate_candles(frame([0]), "3m")
