"""The feature pipeline: candles -> schema-ordered, validated feature matrix.

Used by training, backtesting, live inference and paper trading. Every
indicator comes from ``app.features.indicators``; every name, order and
parameter comes from the JSON schema.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from app.core.logging import get_logger
from app.data.timeframes import timeframe_to_ms
from app.data.validation import CANDLE_COLUMNS, validate_candles
from app.features import indicators as ind
from app.features.definitions import base_feature_defs, context_column
from app.features.multitimeframe import align_context
from app.features.schema import FeatureSchema, SchemaMismatchError

log = get_logger(__name__)


class FeatureUnavailableError(ValueError):
    """The requested row has missing/invalid features (warm-up, gap, bad data)."""


# --------------------------------------------------------------------- core

def _compute_block(df: pd.DataFrame, p: dict) -> dict[str, pd.Series]:
    """All base features for ONE contiguous run of candles."""
    o, h, l, c, v = (df[k] for k in ("open", "high", "low", "close", "volume"))
    cols: dict[str, pd.Series] = {}

    for n in p["return_periods"]:
        cols[f"ret_{n}"] = ind.pct_return(c, n)
    k = p["momentum_period"]
    cols[f"mom_{k}"] = ind.pct_return(c, k)

    spans = sorted(set(p["ema_spans"]) | {s for pair in p["ema_spread_pairs"] for s in pair})
    emas = {s: ind.ema(c, s) for s in spans}
    for s in p["ema_spans"]:
        cols[f"dist_ema_{s}"] = ind._safe_div(c, emas[s]) - 1.0
    for a, b in p["ema_spread_pairs"]:
        cols[f"ema_spread_{a}_{b}"] = ind._safe_div(emas[a], emas[b]) - 1.0

    cols[f"rsi_{p['rsi_period']}"] = ind.rsi(c, p["rsi_period"])

    m = ind.macd(c, **p["macd"])
    cols["macd_pct"] = ind._safe_div(m["macd"], c)
    cols["macd_signal_pct"] = ind._safe_div(m["signal"], c)
    cols["macd_hist_pct"] = ind._safe_div(m["hist"], c)

    bbp = p["bollinger"]
    bb = ind.bollinger(c, bbp["period"], bbp["num_std"], bbp["ddof"])
    cols[f"bb_width_pct_{bbp['period']}"] = ind._safe_div(bb["upper"] - bb["lower"], bb["middle"])
    cols[f"bb_pos_{bbp['period']}"] = ind._safe_div(c - bb["lower"], bb["upper"] - bb["lower"])

    n = p["atr_period"]
    cols[f"atr_pct_{n}"] = ind._safe_div(ind.atr(h, l, c, n, "wilder"), c)

    n = p["adx_period"]
    a = ind.adx(h, l, c, n)
    cols[f"adx_{n}"] = a["adx"]
    cols[f"plus_di_{n}"] = a["plus_di"]
    cols[f"minus_di_{n}"] = a["minus_di"]
    cols[f"di_spread_{n}"] = a["plus_di"] - a["minus_di"]

    ret_1 = ind.pct_return(c, 1)
    for w in p["volatility_windows"]:
        cols[f"volatility_{w}"] = ind.rolling_std(ret_1, w)

    rw = p["range_window"]
    cols[f"range_pos_{rw}"] = ind.range_position(h, l, c, rw)
    cols["hl_range_pct"] = ind._safe_div(h - l, c)
    cols["body_pct"] = ind._safe_div(c - o, o)

    vw = p["volume_window"]
    cols[f"volume_ratio_{vw}"] = ind.volume_ratio(v, vw)
    cols[f"volume_z_{vw}"] = ind.zscore(v, vw)
    return cols


def compute_features(
    candles: pd.DataFrame,
    timeframe: str,
    schema: FeatureSchema,
    *,
    validate: bool = True,
) -> pd.DataFrame:
    """Base feature set for one timeframe.

    Returns ``timestamp`` + every base feature (schema order). Rows inside a
    warm-up (from the series start or from a missing-candle gap) are NaN.
    """
    defs = base_feature_defs(schema.params)
    names = [d.name for d in defs]
    if names != schema.base_features:
        raise SchemaMismatchError("Feature definitions differ from the schema's base features.")

    if validate:
        candles, _ = validate_candles(candles[CANDLE_COLUMNS], timeframe)
    candles = candles.reset_index(drop=True)
    if candles.empty:
        return pd.DataFrame({"timestamp": pd.Series(dtype="int64"),
                             **{n: pd.Series(dtype="float64") for n in names}})

    step = timeframe_to_ms(timeframe)
    ts = candles["timestamp"].to_numpy(dtype="int64")
    segment = np.r_[0, np.cumsum(np.diff(ts) != step)]
    n_segments = int(segment[-1]) + 1

    if n_segments == 1:
        blocks = [pd.DataFrame(_compute_block(candles, schema.params), index=candles.index)]
    else:
        log.info("features.segments", extra={"timeframe": timeframe, "segments": n_segments})
        blocks = [
            pd.DataFrame(_compute_block(part, schema.params), index=part.index)
            for _, part in candles.groupby(segment, sort=True)
        ]
    feats = pd.concat(blocks).sort_index()[names]

    # Warm-up masking: position of each row inside its contiguous segment.
    seg_start = np.r_[0, np.flatnonzero(np.diff(segment)) + 1]
    seg_pos = np.arange(len(ts)) - np.repeat(seg_start, np.diff(np.r_[seg_start, len(ts)]))
    values = feats.to_numpy(dtype="float64", copy=True)
    warm = np.array([d.warmup_bars for d in defs])
    values[seg_pos[:, None] < warm[None, :]] = np.nan
    values[~np.isfinite(values)] = np.nan

    out = pd.DataFrame(values, columns=names)
    out.insert(0, "timestamp", ts)
    return out


def build_feature_frame(
    base_candles: pd.DataFrame,
    schema: FeatureSchema,
    context_candles: dict[str, pd.DataFrame] | None = None,
) -> pd.DataFrame:
    """Full model feature frame: ``timestamp``, ``datetime``, schema feature_order."""
    base_tf = schema.base_timeframe
    frame = compute_features(base_candles, base_tf, schema)

    context_candles = context_candles or {}
    ctx_cfg = schema.context
    for tf in ctx_cfg["timeframes"]:
        if tf not in context_candles:
            raise SchemaMismatchError(f"Schema {schema.id} needs {tf} context candles.")
        ctx = compute_features(context_candles[tf], tf, schema)
        ctx = ctx[["timestamp", *ctx_cfg["features"]]].rename(
            columns={f: context_column(tf, f) for f in ctx_cfg["features"]}
        )
        aligned = align_context(
            frame["timestamp"], base_tf, ctx, tf,
            max_staleness_bars=ctx_cfg["max_staleness_bars"],
        )
        frame = pd.concat([frame, aligned], axis=1)

    frame = frame[["timestamp", *schema.feature_order]]
    schema.validate_columns(frame.columns[1:])
    frame.insert(1, "datetime", pd.to_datetime(frame["timestamp"], unit="ms", utc=True))
    return frame


# ------------------------------------------------------------- consumers

def valid_mask(frame: pd.DataFrame, schema: FeatureSchema) -> pd.Series:
    values = frame[schema.feature_order].to_numpy(dtype="float64")
    return pd.Series(np.isfinite(values).all(axis=1), index=frame.index)


def training_matrix(frame: pd.DataFrame, schema: FeatureSchema) -> tuple[pd.DataFrame, pd.Series]:
    """Rows with every feature valid -> (X in schema order, timestamps).

    Invalid rows are dropped explicitly and counted; nothing is filled.
    """
    schema.validate_columns([c for c in frame.columns if c not in ("timestamp", "datetime")])
    mask = valid_mask(frame, schema)
    dropped = int((~mask).sum())
    if dropped:
        log.info("features.rows_dropped", extra={"invalid_rows": dropped, "valid_rows": int(mask.sum())})
    X = frame.loc[mask, schema.feature_order].astype("float64")
    return X, frame.loc[mask, "timestamp"]


def inference_row(
    frame: pd.DataFrame, schema: FeatureSchema, *, expected_timestamp: int | None = None
) -> pd.DataFrame:
    """The latest row as a 1-row model input. Raises if anything is invalid."""
    if frame.empty:
        raise FeatureUnavailableError("No feature rows.")
    schema.validate_columns([c for c in frame.columns if c not in ("timestamp", "datetime")])
    last = frame.iloc[[-1]]
    if expected_timestamp is not None and int(last["timestamp"].iloc[0]) != expected_timestamp:
        raise FeatureUnavailableError(
            f"Latest feature row {int(last['timestamp'].iloc[0])} != expected candle {expected_timestamp}."
        )
    X = last[schema.feature_order].astype("float64")
    bad = [c for c in X.columns if not np.isfinite(X[c].iloc[0])]
    if bad:
        raise FeatureUnavailableError(f"Invalid features in latest row: {bad}")
    return X.reset_index(drop=True)


def missing_value_stats(frame: pd.DataFrame, schema: FeatureSchema) -> pd.DataFrame:
    """Per feature: NaN count and first valid timestamp."""
    rows = []
    for name in schema.feature_order:
        col = frame[name]
        finite = np.isfinite(col.to_numpy(dtype="float64"))
        first = frame.loc[finite, "datetime"].iloc[0] if finite.any() else None
        rows.append({"feature": name, "nan": int((~finite).sum()),
                     "nan_pct": round(100 * (~finite).mean(), 2), "first_valid": first})
    return pd.DataFrame(rows)
