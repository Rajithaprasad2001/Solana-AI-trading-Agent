"""Strict validation of OHLCV candles.

Policy:
- Corrupted rows (non-finite, non-positive prices, negative volume, broken
  OHLC relationships, off-grid timestamps) -> DataValidationError. Nothing is
  silently repaired or dropped.
- Exact duplicate candles -> deduplicated and counted.
- Conflicting duplicates (same timestamp, different values) -> error.
- Still-forming candles (open + timeframe > now) -> dropped and counted.
- Missing candles -> reported as gaps, never filled with invented data.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd

from app.core.logging import get_logger
from app.data.timeframes import timeframe_to_ms

log = get_logger(__name__)

CANDLE_COLUMNS = ["timestamp", "open", "high", "low", "close", "volume"]
PRICE_COLUMNS = ["open", "high", "low", "close"]
_REL_TOL = 1e-9  # float tolerance for OHLC comparisons
_MAX_LOGGED_ISSUES = 20


class DataValidationError(ValueError):
    def __init__(self, message: str, issues: list[dict] | None = None) -> None:
        super().__init__(message)
        self.issues = issues or []


@dataclass(frozen=True)
class Gap:
    """A run of missing candles: first and last missing open times (ms)."""

    first_missing_ms: int
    last_missing_ms: int
    missing: int


@dataclass
class ValidationReport:
    symbol: str
    timeframe: str
    rows_in: int = 0
    rows_out: int = 0
    duplicates_dropped: int = 0
    incomplete_dropped: int = 0
    gaps: list[Gap] = field(default_factory=list)

    @property
    def missing_candles(self) -> int:
        return sum(gap.missing for gap in self.gaps)

    def to_dict(self) -> dict:
        data = asdict(self)
        data["missing_candles"] = self.missing_candles
        return data


def empty_candles() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "timestamp": pd.Series(dtype="int64"),
            **{c: pd.Series(dtype="float64") for c in CANDLE_COLUMNS[1:]},
        }
    )


def candles_from_raw(raw: list[list]) -> pd.DataFrame:
    """Convert ccxt ``[[ts, o, h, l, c, v], ...]`` to a typed frame (no validation)."""
    if not raw:
        return empty_candles()
    if any(len(row) < 6 for row in raw):
        raise DataValidationError("Candle rows must have 6 fields [ts, o, h, l, c, v].")
    df = pd.DataFrame([row[:6] for row in raw], columns=CANDLE_COLUMNS)
    ts = pd.to_numeric(df["timestamp"], errors="coerce")
    if ts.isna().any() or (ts % 1 != 0).any():
        raise DataValidationError("Candle timestamps must be integer milliseconds.")
    df["timestamp"] = ts.astype("int64")
    for column in CANDLE_COLUMNS[1:]:
        df[column] = pd.to_numeric(df[column], errors="coerce").astype("float64")
    return df


def find_gaps(timestamps: np.ndarray | pd.Series, timeframe: str) -> list[Gap]:
    """Gaps in a sorted, unique series of candle open times."""
    step = timeframe_to_ms(timeframe)
    ts = np.asarray(timestamps, dtype="int64")
    if ts.size < 2:
        return []
    diffs = np.diff(ts)
    gaps = []
    for i in np.flatnonzero(diffs > step):
        missing = int(diffs[i] // step) - 1
        gaps.append(Gap(int(ts[i] + step), int(ts[i + 1] - step), missing))
    return gaps


def _row_issues(df: pd.DataFrame, step: int) -> list[dict]:
    values = df[CANDLE_COLUMNS[1:]].to_numpy(dtype="float64")
    o, h, l, c, v = values.T
    tol = _REL_TOL * np.nanmax(np.abs(values[:, :4]), axis=1, initial=1.0)

    checks = {
        "non_finite": ~np.isfinite(values).all(axis=1),
        "non_positive_price": (values[:, :4] <= 0).any(axis=1),
        "negative_volume": v < 0,
        "high_below_open_close": h + tol < np.maximum(o, c),
        "low_above_open_close": l - tol > np.minimum(o, c),
        "high_below_low": h + tol < l,
        "timestamp_off_grid": (df["timestamp"].to_numpy() % step) != 0,
    }
    issues = []
    for reason, mask in checks.items():
        for idx in np.flatnonzero(np.nan_to_num(mask, nan=True).astype(bool)):
            issues.append({"timestamp": int(df["timestamp"].iloc[idx]), "reason": reason})
    return issues


def validate_candles(
    df: pd.DataFrame,
    timeframe: str,
    *,
    symbol: str = "",
    now_ms: int | None = None,
) -> tuple[pd.DataFrame, ValidationReport]:
    """Validate and normalize candles. Returns (clean_sorted_df, report)."""
    step = timeframe_to_ms(timeframe)
    report = ValidationReport(symbol=symbol, timeframe=timeframe, rows_in=len(df))

    missing_cols = [c for c in CANDLE_COLUMNS if c not in df.columns]
    if missing_cols:
        raise DataValidationError(f"Missing candle columns: {missing_cols}")

    out = df[CANDLE_COLUMNS].copy()
    if out.empty:
        return out.reset_index(drop=True), report

    # 1. Drop still-forming candles first; they are expected, not corrupt.
    if now_ms is not None:
        closed = (out["timestamp"] + step) <= now_ms
        report.incomplete_dropped = int((~closed).sum())
        out = out.loc[closed]

    # 2. Corrupted rows -> hard failure.
    issues = _row_issues(out, step)
    if issues:
        for issue in issues[:_MAX_LOGGED_ISSUES]:
            log.error("candles.invalid", extra={"symbol": symbol, "timeframe": timeframe, **issue})
        raise DataValidationError(
            f"{len(issues)} invalid candle(s) for {symbol} {timeframe}: "
            f"{sorted({i['reason'] for i in issues})}",
            issues,
        )

    # 3. Duplicates: identical -> drop; conflicting -> hard failure.
    dup_mask = out.duplicated("timestamp", keep=False)
    if dup_mask.any():
        dups = out.loc[dup_mask]
        conflicting = dups.groupby("timestamp").filter(
            lambda g: len(g.drop_duplicates()) > 1
        )
        if not conflicting.empty:
            stamps = sorted(conflicting["timestamp"].unique().tolist())
            log.error(
                "candles.conflicting_duplicates",
                extra={"symbol": symbol, "timeframe": timeframe, "timestamps": stamps[:_MAX_LOGGED_ISSUES]},
            )
            raise DataValidationError(
                f"{len(stamps)} timestamp(s) with conflicting candle values",
                [{"timestamp": t, "reason": "conflicting_duplicate"} for t in stamps],
            )
        before = len(out)
        out = out.drop_duplicates("timestamp")
        report.duplicates_dropped = before - len(out)
        log.warning(
            "candles.duplicates_dropped",
            extra={"symbol": symbol, "timeframe": timeframe, "count": report.duplicates_dropped},
        )

    out = out.sort_values("timestamp").reset_index(drop=True)

    # 4. Gaps: report only.
    report.gaps = find_gaps(out["timestamp"], timeframe)
    if report.gaps:
        log.warning(
            "candles.gaps",
            extra={
                "symbol": symbol,
                "timeframe": timeframe,
                "gaps": len(report.gaps),
                "missing_candles": report.missing_candles,
            },
        )

    report.rows_out = len(out)
    return out, report


def add_datetime(df: pd.DataFrame) -> pd.DataFrame:
    """Add a UTC ``datetime`` column (candle open time) from ``timestamp``."""
    out = df.copy()
    out["datetime"] = pd.to_datetime(out["timestamp"], unit="ms", utc=True)
    return out
