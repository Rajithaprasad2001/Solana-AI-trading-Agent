"""Performance analytics with uncertainty (docs/BACKTESTING.md §5).

Money figures are computed in Decimal and reported as rounded floats. Ratios
use daily returns of the equity curve (last close of each UTC day, the
initial balance as day 0), annualised with 365 days (crypto trades every day).

Uncertainty
- trade level: bootstrap (10,000 resamples, fixed seed) of the mean R multiple and of the mean
  net return per trade; 95% percentile interval and the share of resamples with a mean <= 0
- daily level: moving-block bootstrap (7-day blocks, 2,000 resamples) of the annualised Sharpe ratio
- verdict (pre-registered, docs/BACKTEST_PROTOCOL.md): "evidence of positive expectancy" only with
  >= 30 trades AND a 95% interval of the mean R entirely above 0 AND a positive net return.
"""

from __future__ import annotations

import math
from collections import Counter
from decimal import Decimal

import numpy as np
import pandas as pd

from app.features.indicators import pct_return       # the single return implementation of the project
from app.risk.money import ZERO, D

DAY_MS = 86_400_000
MIN_TRADES = 30
R_BINS = (-math.inf, -1.5, -1.0, -0.5, 0.0, 0.5, 1.0, 1.5, 2.0, 3.0, math.inf)


def _f(x, nd: int = 6):
    if x is None:
        return None
    x = float(x)
    return round(x, nd) if math.isfinite(x) else None


def daily_equity(curve: list, initial: Decimal, start_ms: int) -> pd.Series:
    """Equity at the last close of each UTC day, preceded by the initial balance."""
    if not curve:
        return pd.Series([float(initial)], index=[pd.Timestamp(start_ms, unit="ms", tz="UTC").normalize()])
    ts = np.array([c[0] for c in curve], dtype="int64")
    eq = np.array([float(c[1]) for c in curve])
    # a close at exactly 00:00 belongs to the previous day
    day = (ts - 1) // DAY_MS
    last = np.r_[day[1:] != day[:-1], True]
    idx = pd.to_datetime(day[last] * DAY_MS, unit="ms", utc=True)
    s = pd.Series(eq[last], index=idx)
    s0 = pd.Series([float(initial)], index=[idx[0] - pd.Timedelta(days=1)])
    return pd.concat([s0, s])


def _ratio_stats(r: np.ndarray) -> tuple:
    if len(r) < 2 or r.std(ddof=1) == 0:
        return None, None
    sharpe = r.mean() / r.std(ddof=1) * math.sqrt(365)
    down = math.sqrt(float(np.mean(np.minimum(r, 0.0) ** 2)))
    sortino = r.mean() / down * math.sqrt(365) if down > 0 else None
    return sharpe, sortino


def block_bootstrap_sharpe(r: np.ndarray, *, block: int = 7, n: int = 2000, seed: int = 9) -> dict | None:
    if len(r) < 3 * block:
        return None
    rng = np.random.default_rng(seed)
    k = math.ceil(len(r) / block)
    starts = rng.integers(0, len(r) - block + 1, size=(n, k))
    idx = (starts[:, :, None] + np.arange(block)[None, None, :]).reshape(n, -1)[:, :len(r)]
    sample = r[idx]
    sd = sample.std(axis=1, ddof=1)
    ok = sd > 0
    sh = sample[ok].mean(axis=1) / sd[ok] * math.sqrt(365)
    if not len(sh):
        return None
    return {"ci95": [_f(np.quantile(sh, 0.025), 3), _f(np.quantile(sh, 0.975), 3)],
            "share_le_0": _f((sh <= 0).mean(), 4), "method": f"moving-block bootstrap, {block}-day blocks, {n} resamples"}


def bootstrap_mean(x: np.ndarray, *, n: int = 10_000, seed: int = 7) -> dict | None:
    if len(x) < 5:
        return None
    rng = np.random.default_rng(seed)
    means = rng.choice(x, size=(n, len(x)), replace=True).mean(axis=1)
    return {"ci95": [_f(np.quantile(means, 0.025)), _f(np.quantile(means, 0.975))],
            "share_le_0": _f((means <= 0).mean(), 4)}


def _streak(signs: list[int]) -> int:
    best = cur = 0
    for x in signs:
        cur = cur + 1 if x < 0 else 0
        best = max(best, cur)
    return best


def trade_stats(trades: list) -> dict:
    n = len(trades)
    pnl = [D(t["net_pnl"]) for t in trades]
    wins = [p for p in pnl if p > 0]
    losses = [p for p in pnl if p < 0]
    r = np.array([float(t["r_multiple"]) for t in trades if t.get("r_multiple") is not None])
    ret = np.array([float(t["return_on_notional"]) for t in trades])
    gw, gl = sum(wins, ZERO), -sum(losses, ZERO)
    hold_h = [(t["exit_ts"] - t["entry_ts"]) / 3_600_000 for t in trades]
    out = {
        "trades": n, "winning": len(wins), "losing": len(losses), "breakeven": n - len(wins) - len(losses),
        "win_rate": _f(len(wins) / n, 4) if n else None,
        "profit_factor": _f(gw / gl, 4) if gl > 0 else None,
        "gross_profit": _f(gw, 2), "gross_loss": _f(-gl, 2),
        "avg_win": _f(gw / len(wins), 2) if wins else None,
        "avg_loss": _f(-gl / len(losses), 2) if losses else None,
        "expectancy": _f(sum(pnl, ZERO) / n, 4) if n else None,
        "expectancy_r": _f(r.mean(), 4) if len(r) else None,
        "expectancy_r_t_stat": _f(r.mean() / (r.std(ddof=1) / math.sqrt(len(r))), 3)
        if len(r) > 2 and r.std(ddof=1) > 0 else None,
        "mean_return_per_trade": _f(ret.mean()) if n else None,
        "avg_holding_hours": _f(np.mean(hold_h), 2) if n else None,
        "max_consecutive_losses": _streak([1 if p > 0 else -1 if p < 0 else 0 for p in pnl]),
        "bootstrap_mean_r": bootstrap_mean(r),
        "bootstrap_mean_return": bootstrap_mean(ret),
    }
    return out


def distribution(trades: list) -> dict:
    r = [float(t["r_multiple"]) for t in trades if t.get("r_multiple") is not None]
    hist = Counter()
    for x in r:
        for lo, hi in zip(R_BINS[:-1], R_BINS[1:]):
            if lo <= x < hi:
                hist[f"[{lo:g}, {hi:g})"] += 1
                break
    reasons = Counter(t["exit_reasons"][-1] for t in trades if t["exit_reasons"])
    q = np.quantile(r, [0.05, 0.25, 0.5, 0.75, 0.95]).tolist() if r else None
    return {"r_histogram": {f"[{lo:g}, {hi:g})": hist.get(f"[{lo:g}, {hi:g})", 0)
                            for lo, hi in zip(R_BINS[:-1], R_BINS[1:])},
            "r_quantiles_5_25_50_75_95": [_f(x, 3) for x in q] if q else None,
            "exit_reasons": dict(reasons)}


def compute_metrics(result) -> dict:
    initial = result.initial_balance
    curve, trades = result.curve, result.trades
    final = result.final_equity
    totals = result.totals
    costs = totals["fees"] + totals["slippage"] + totals["funding"]
    net = final - initial
    daily = daily_equity(curve, initial, result.start_ms)
    r = pct_return(daily, 1).dropna().to_numpy()
    sharpe, sortino = _ratio_stats(r)
    days = (result.end_ms - result.start_ms) / DAY_MS
    total_ret = float(final / initial) - 1
    cagr = (float(final / initial) ** (365 / days) - 1) if days > 0 and final > 0 else None
    dd = max((float(c[4]) for c in curve), default=0.0)
    calmar = cagr / dd if cagr is not None and dd > 0 else None
    monthly = daily.resample("ME").last()
    monthly = pct_return(pd.concat([daily.iloc[:1], monthly]), 1).dropna()
    exposure_share = (sum(1 for c in curve if c[5] > 0) / len(curve)) if curve else 0.0
    side_stats = {name: trade_stats([t for t in trades if t["side"] == side])
                  for name, side in (("long", "BUY"), ("short", "SELL"))}
    for name, side in (("long", "BUY"), ("short", "SELL")):
        side_stats[name]["net_pnl"] = _f(sum((D(t["net_pnl"]) for t in trades if t["side"] == side), ZERO), 2)
    ts = trade_stats(trades)
    return {
        "initial_balance": _f(initial, 2), "final_balance": _f(final, 2),
        "net_pnl": _f(net, 2), "net_return": _f(total_ret),
        "gross_pnl": _f(net + costs, 2), "gross_return": _f((net + costs) / initial),
        "total_fees": _f(totals["fees"], 2), "total_slippage": _f(totals["slippage"], 2),
        "total_funding": _f(totals["funding"], 2), "total_costs": _f(costs, 2),
        **{k: ts[k] for k in ("trades", "winning", "losing", "breakeven", "win_rate", "profit_factor", "avg_win",
                              "avg_loss", "expectancy", "expectancy_r", "expectancy_r_t_stat",
                              "mean_return_per_trade", "avg_holding_hours", "max_consecutive_losses")},
        "max_drawdown": _f(dd), "sharpe": _f(sharpe, 3), "sortino": _f(sortino, 3), "calmar": _f(calmar, 3),
        "cagr": _f(cagr), "days": _f(days, 1), "time_in_market": _f(exposure_share, 4),
        "long": side_stats["long"], "short": side_stats["short"],
        "uncertainty": {"bootstrap_mean_r": ts["bootstrap_mean_r"],
                        "bootstrap_mean_return_per_trade": ts["bootstrap_mean_return"],
                        "sharpe_block_bootstrap": block_bootstrap_sharpe(r) if len(r) else None},
        "verdict": verdict(ts, total_ret),
        "monthly_returns": {k.strftime("%Y-%m"): _f(v) for k, v in monthly.items()},
        "daily_pnl": {k.strftime("%Y-%m-%d"): _f(v, 2) for k, v in daily.diff().dropna().items()},
        "distribution": distribution(trades),
    }


def verdict(ts: dict, total_return: float) -> dict:
    n = ts["trades"]
    boot = ts.get("bootstrap_mean_r")
    if n == 0:
        code, text = "no_trades", "no trades: nothing to evaluate"
    elif n < MIN_TRADES:
        code, text = "insufficient_trades", f"{n} trades < {MIN_TRADES}: too few to support any claim"
    elif boot and boot["ci95"][0] is not None and boot["ci95"][0] > 0 and total_return > 0:
        code, text = "positive_expectancy_evidence", ("95% bootstrap interval of the mean R is above 0 on this "
                                                      "period; one period only, not proof of a durable edge")
    else:
        code, text = "no_evidence_of_edge", "the 95% interval of the mean R includes 0 (or the net return is <= 0)"
    return {"code": code, "detail": text, "min_trades": MIN_TRADES}


def drawdown_stats(curve: list) -> dict:
    """Depth, duration and recovery of drawdowns (from the equity curve)."""
    if not curve:
        return {}
    eq = np.array([float(c[1]) for c in curve])
    ts = np.array([c[0] for c in curve], dtype="int64")
    peak = np.maximum.accumulate(eq)
    dd = 1 - eq / peak
    episodes, start = [], None
    for i in range(len(eq)):
        if dd[i] > 0 and start is None:
            start = i
        if start is not None and (dd[i] == 0 or i == len(eq) - 1):
            seg = dd[start:i + 1]
            j = start + int(seg.argmax())
            episodes.append({"start": int(ts[start - 1] if start else ts[start]), "trough": int(ts[j]),
                             "end": int(ts[i]) if dd[i] == 0 else None, "depth": float(seg.max()),
                             "duration_hours": (ts[i] - ts[start]) / 3_600_000})
            start = None
    episodes.sort(key=lambda e: -e["depth"])
    under = float((dd > 0).mean())
    return {"max_drawdown": _f(dd.max()), "time_under_water": _f(under, 4), "episodes": len(episodes),
            "worst": [{**e, "depth": _f(e["depth"]), "duration_hours": _f(e["duration_hours"], 1)}
                      for e in episodes[:5]]}


__all__ = ["MIN_TRADES", "block_bootstrap_sharpe", "bootstrap_mean", "compute_metrics", "daily_equity",
           "distribution", "drawdown_stats", "trade_stats", "verdict"]
