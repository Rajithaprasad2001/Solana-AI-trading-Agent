"""Trading evaluation of model predictions (vectorised where possible).

Rules (deliberately simple and conservative; the full event-driven
backtester with stops comes in Phase 8):
- A decision is taken at the close of each candle that has a prediction.
- A trade opens only if the predicted class is BUY or SELL **and** its
  probability >= ``confidence_threshold``; otherwise nothing happens.
- Entry at the next candle's open, exit at the close of candle t + horizon,
  with the same fees and slippage as the labels (``CostModel``).
- One position at a time: signals while a position is open are ignored.
- Position size = ``position_fraction`` x current equity (1.0 = fully
  invested, no leverage), compounding.
- Equity is marked to market at every candle close (liquidation value,
  i.e. including exit costs), so drawdown includes open-trade losses.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd

from app.data.timeframes import timeframe_to_ms
from app.features.indicators import pct_return
from app.ml.costs import CostModel
from app.ml.labels import BUY, CLASSES, SELL

DAY_MS = 86_400_000


@dataclass(frozen=True)
class TradingConfig:
    confidence_threshold: float = 0.5
    horizon_bars: int = 6
    timeframe: str = "1h"
    position_fraction: float = 1.0
    allow_short: bool = True
    costs: CostModel = CostModel()

    def to_dict(self) -> dict:
        return asdict(self)


def _f(x, nd=6):
    if x is None:
        return None
    x = float(x)
    return round(x, nd) if np.isfinite(x) else None


def _trade_stats(r: np.ndarray, rng_seed: int = 0) -> dict:
    n = len(r)
    if n == 0:
        return {"trades": 0, "win_rate": None, "expectancy": None, "avg_win": None, "avg_loss": None,
                "profit_factor": None, "expectancy_t_stat": None, "expectancy_ci95": None}
    wins, losses = r[r > 0], r[r < 0]
    stats = {
        "trades": int(n),
        "win_rate": _f((r > 0).mean(), 4),
        "expectancy": _f(r.mean()),
        "avg_win": _f(wins.mean()) if len(wins) else None,
        "avg_loss": _f(losses.mean()) if len(losses) else None,
        "profit_factor": _f(wins.sum() / -losses.sum(), 4) if len(losses) and losses.sum() != 0 else None,
        "expectancy_t_stat": _f(r.mean() / (r.std(ddof=1) / np.sqrt(n)), 3) if n > 2 and r.std(ddof=1) > 0 else None,
    }
    if n >= 10:
        rng = np.random.default_rng(rng_seed)
        boots = rng.choice(r, size=(5000, n), replace=True).mean(axis=1)
        stats["expectancy_ci95"] = [_f(np.quantile(boots, 0.025)), _f(np.quantile(boots, 0.975))]
    else:
        stats["expectancy_ci95"] = None
    return stats


def _curve_stats(equity: pd.Series) -> dict:
    if equity.empty:
        return {"total_return": 0.0, "max_drawdown": 0.0, "sharpe": None, "sortino": None, "days": 0}
    peak = equity.cummax()
    dd = (equity / peak - 1.0).min()
    daily = equity.resample("1D").last().dropna()
    rets = pct_return(daily, 1).dropna()  # single return implementation (indicators.py)
    sharpe = sortino = None
    if len(rets) > 1 and rets.std(ddof=1) > 0:
        sharpe = rets.mean() / rets.std(ddof=1) * np.sqrt(365)
        downside = np.sqrt(np.mean(np.minimum(rets, 0.0) ** 2))
        sortino = rets.mean() / downside * np.sqrt(365) if downside > 0 else None
    return {
        "total_return": _f(equity.iloc[-1] / equity.iloc[0] - 1.0),
        "max_drawdown": _f(dd),
        "sharpe": _f(sharpe, 3),
        "sortino": _f(sortino, 3),
        "days": _f((equity.index[-1] - equity.index[0]).total_seconds() / 86400, 1),
    }


def simulate_trades(
    decision_ts: np.ndarray,
    proba: np.ndarray,
    candles: pd.DataFrame,
    cfg: TradingConfig,
) -> dict:
    """Run the trading rules. Returns {'metrics', 'trades', 'equity'}."""
    step = timeframe_to_ms(cfg.timeframe)
    h = cfg.horizon_bars
    decision_ts = np.asarray(decision_ts, dtype="int64")
    proba = np.asarray(proba, dtype="float64")
    if len(decision_ts) != len(proba):
        raise ValueError("decision_ts and proba length mismatch")
    if len(decision_ts) and not (np.diff(decision_ts) > 0).all():
        raise ValueError("decision timestamps must be increasing")

    c = candles.set_index("timestamp")
    opens, closes = c["open"], c["close"]

    pred_idx = np.argmax(proba, axis=1) if len(proba) else np.array([], dtype=int)
    pred_cls = np.array(CLASSES)[pred_idx] if len(proba) else np.array([], dtype=int)
    conf = proba[np.arange(len(proba)), pred_idx] if len(proba) else np.array([])
    wants = ((pred_cls == BUY) | ((pred_cls == SELL) & cfg.allow_short)) & (conf >= cfg.confidence_threshold)

    trades = []
    busy_until = -1
    skipped = 0
    for i in np.flatnonzero(wants):
        t = int(decision_ts[i])
        if t < busy_until:
            continue
        entry_ts, exit_ts = t + step, t + h * step
        bars = np.arange(entry_ts, exit_ts + 1, step)
        if not np.isin(bars, c.index.to_numpy()).all():
            skipped += 1  # horizon not fully covered by data / gap
            continue
        side = "LONG" if pred_cls[i] == BUY else "SHORT"
        entry_px, exit_px = float(opens[entry_ts]), float(closes[exit_ts])
        ret = cfg.costs.long_return(entry_px, exit_px) if side == "LONG" else cfg.costs.short_return(entry_px, exit_px)
        trades.append({"decision_ts": t, "entry_ts": entry_ts, "exit_ts": exit_ts, "side": side,
                       "confidence": float(conf[i]), "entry_open": entry_px, "exit_close": exit_px,
                       "net_return": float(ret)})
        busy_until = exit_ts  # next decision allowed at the close of the exit candle
    trades_df = pd.DataFrame(trades, columns=["decision_ts", "entry_ts", "exit_ts", "side", "confidence",
                                              "entry_open", "exit_close", "net_return"])

    # ---- bar-level equity, marked to market at each close
    if len(decision_ts):
        span_end = max(int(decision_ts[-1]), int(trades_df["exit_ts"].max()) if len(trades_df) else 0)
        span = c.loc[int(decision_ts[0]):span_end]
    else:
        span = c.iloc[0:0]
    equity_values = np.ones(len(span))
    if len(span):
        span_ts = span.index.to_numpy()
        span_close = span["close"].to_numpy()
        f = cfg.position_fraction
        eq = 1.0
        last_pos = 0
        for tr in trades_df.itertuples():
            a = np.searchsorted(span_ts, tr.entry_ts)
            b = np.searchsorted(span_ts, tr.exit_ts)
            equity_values[last_pos:a] = eq
            marks = span_close[a:b + 1]
            mtm = (cfg.costs.long_return(tr.entry_open, marks) if tr.side == "LONG"
                   else cfg.costs.short_return(tr.entry_open, marks))
            equity_values[a:b + 1] = eq * (1 + f * mtm)
            eq = eq * (1 + f * tr.net_return)
            last_pos = b + 1
        equity_values[last_pos:] = eq
    equity = pd.Series(equity_values, index=pd.to_datetime(span.index, unit="ms", utc=True), name="equity")

    r = trades_df["net_return"].to_numpy() * cfg.position_fraction
    metrics = {
        **_curve_stats(equity),
        **_trade_stats(r),
        "decisions": int(len(decision_ts)),
        "signals_above_threshold": int(wants.sum()),
        "skipped_incomplete_horizon": int(skipped),
        "exposure": _f(h * len(trades_df) / max(len(span), 1), 4),
        "long": _trade_stats(r[(trades_df["side"] == "LONG").to_numpy()]),
        "short": _trade_stats(r[(trades_df["side"] == "SHORT").to_numpy()]),
    }
    if len(trades_df):
        metrics["long"]["total_return_contribution"] = _f(np.prod(1 + r[(trades_df["side"] == "LONG").to_numpy()]) - 1)
        metrics["short"]["total_return_contribution"] = _f(np.prod(1 + r[(trades_df["side"] == "SHORT").to_numpy()]) - 1)
    return {"metrics": metrics, "trades": trades_df, "equity": equity}


def period_returns(curve: pd.Series, bounds: list) -> list[float | None]:
    """Growth of a value curve (equity or price) between consecutive boundaries.

    Uses the last value at or before each boundary (``asof``), so a trade that is
    open across a boundary is split at its mark-to-market value. Returns ``None``
    for an empty period (start >= end) or where the curve has no value yet.
    """
    out: list[float | None] = []
    for start, end in zip(bounds[:-1], bounds[1:]):
        v0, v1 = curve.asof(start), curve.asof(end)
        ok = start < end and pd.notna(v0) and pd.notna(v1) and v0 != 0
        out.append(_f(v1 / v0 - 1.0) if ok else None)
    return out


def buy_and_hold(candles: pd.DataFrame, start_ts: int, end_ts: int, costs: CostModel) -> dict:
    """Benchmark: buy at the open after ``start_ts``, mark to market, sell at the close of ``end_ts``."""
    c = candles.set_index("timestamp")
    span = c.loc[start_ts:end_ts]
    if len(span) < 2:
        return {"total_return": None}
    entry = float(c["open"].loc[span.index[1]]) if span.index[1] in c.index else float(span["close"].iloc[0])
    marks = span["close"].iloc[1:]
    eq = pd.Series(1 + costs.long_return(entry, marks.to_numpy()),
                   index=pd.to_datetime(marks.index, unit="ms", utc=True))
    eq = pd.concat([pd.Series([1.0], index=pd.to_datetime([span.index[0]], unit="ms", utc=True)), eq])
    return _curve_stats(eq)
