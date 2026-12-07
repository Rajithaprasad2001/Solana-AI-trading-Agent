"""The single implementation of every technical indicator in the platform.

All functions are:
- causal: the value at row i depends only on rows <= i (no look-ahead);
- vectorized (pandas/numpy C loops), no Python per-row loops;
- pure: they never mutate their inputs.

Division by zero yields NaN (never 0 and never inf). Downstream validation
treats NaN as "feature unavailable".

Recursive smoothers (EMA, Wilder) are seeded with the first observation
(``adjust=False``). The seed's weight decays geometrically; see
``app.features.warmup`` for how many bars are needed before a value is
considered converged.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def _safe_div(numerator: pd.Series, denominator: pd.Series) -> pd.Series:
    out = numerator / denominator.where(denominator != 0)
    return out.replace([np.inf, -np.inf], np.nan)


# ----------------------------------------------------------------- smoothers

def ema(series: pd.Series, span: int) -> pd.Series:
    """Exponential moving average, alpha = 2 / (span + 1)."""
    return series.ewm(span=span, adjust=False).mean()


def wilder(series: pd.Series, period: int) -> pd.Series:
    """Wilder's smoothing (RMA), alpha = 1 / period."""
    return series.ewm(alpha=1.0 / period, adjust=False).mean()


def sma(series: pd.Series, window: int) -> pd.Series:
    return series.rolling(window, min_periods=window).mean()


def rolling_std(series: pd.Series, window: int, ddof: int = 1) -> pd.Series:
    return series.rolling(window, min_periods=window).std(ddof=ddof)


# ------------------------------------------------------------------- returns

def pct_return(close: pd.Series, periods: int) -> pd.Series:
    """Simple percentage return over ``periods`` bars: close_t / close_{t-n} - 1."""
    return _safe_div(close, close.shift(periods)) - 1.0


# -------------------------------------------------------------------- oscillators

def rsi(close: pd.Series, period: int = 14, zero_loss_value: float | None = 100.0) -> pd.Series:
    """Wilder RSI in [0, 100].

    ``zero_loss_value``: value when average loss is 0 but average gain > 0
    (100 by definition; ``None`` reproduces the legacy NaN behaviour).
    Flat prices (no gains, no losses) give NaN.
    """
    delta = close.diff()
    avg_gain = wilder(delta.clip(lower=0), period)
    avg_loss = wilder(-delta.clip(upper=0), period)
    rs = _safe_div(avg_gain, avg_loss)
    out = 100.0 - 100.0 / (1.0 + rs)
    if zero_loss_value is not None:
        out = out.mask((avg_loss == 0) & (avg_gain > 0), zero_loss_value)
    return out


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    line = ema(close, fast) - ema(close, slow)
    signal_line = ema(line, signal)
    return pd.DataFrame(
        {"macd": line, "signal": signal_line, "hist": line - signal_line}, index=close.index
    )


def bollinger(close: pd.Series, period: int = 20, num_std: float = 2.0, ddof: int = 1) -> pd.DataFrame:
    middle = sma(close, period)
    std = rolling_std(close, period, ddof=ddof)
    return pd.DataFrame(
        {"middle": middle, "upper": middle + num_std * std, "lower": middle - num_std * std},
        index=close.index,
    )


# ------------------------------------------------------------------ volatility

def true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    """max(H-L, |H-prevC|, |L-prevC|); the first bar has no prevC and uses H-L."""
    prev_close = close.shift(1)
    return pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1
    ).max(axis=1)


def atr(
    high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14, method: str = "wilder"
) -> pd.Series:
    """Average True Range. ``method``: 'wilder' (standard) or 'sma' (legacy)."""
    tr = true_range(high, low, close)
    if method == "wilder":
        return wilder(tr, period)
    if method == "sma":
        return sma(tr, period)
    raise ValueError(f"Unknown ATR method {method!r}")


def adx(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.DataFrame:
    """Wilder's ADX with +DI / -DI, all in [0, 100]."""
    up = high.diff()
    down = -low.diff()
    plus_dm = up.where((up > down) & (up > 0), 0.0)
    minus_dm = down.where((down > up) & (down > 0), 0.0)
    # The first bar has no previous bar: directional movement is undefined.
    plus_dm.iloc[:1] = np.nan
    minus_dm.iloc[:1] = np.nan

    smoothed_tr = wilder(true_range(high, low, close), period)
    plus_di = 100.0 * _safe_div(wilder(plus_dm, period), smoothed_tr)
    minus_di = 100.0 * _safe_div(wilder(minus_dm, period), smoothed_tr)
    dx = 100.0 * _safe_div((plus_di - minus_di).abs(), plus_di + minus_di)
    return pd.DataFrame(
        {"adx": wilder(dx, period), "plus_di": plus_di, "minus_di": minus_di}, index=close.index
    )


# ---------------------------------------------------------------------- range

def range_position(high: pd.Series, low: pd.Series, close: pd.Series, window: int) -> pd.Series:
    """Where the close sits inside the rolling high-low range, in [0, 1]."""
    highest = high.rolling(window, min_periods=window).max()
    lowest = low.rolling(window, min_periods=window).min()
    return _safe_div(close - lowest, highest - lowest)


# --------------------------------------------------------------------- volume

def volume_ratio(volume: pd.Series, window: int) -> pd.Series:
    """Volume relative to its rolling mean (unit-free)."""
    return _safe_div(volume, sma(volume, window))


def zscore(series: pd.Series, window: int, ddof: int = 1) -> pd.Series:
    return _safe_div(series - sma(series, window), rolling_std(series, window, ddof=ddof))
