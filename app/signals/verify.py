"""Non-repainting checks for the signal engine (same method as app/smc/verify.py).

replay   for a cut at base candle j (close T): build everything from the candles
         closed by T only and run the decision series; every decision with
         as_of <= T must equal the full-history decision at the same time.
perturb  replace every candle that was not closed by T (all timeframes,
         including a still-forming HTF candle) with a different random future;
         decisions with as_of <= T must not change.

Decisions are compared as complete serialised records (direction, levels,
confidence, evidence, reasons, model fields, content hash, ...).
"""

from __future__ import annotations

import time

import numpy as np

from app.data.timeframes import timeframe_to_ms
from app.signals.history import build_context, run_history


def _series(candles, symbol, engine, *, schema, smc_config, ml_source, start_ms, as_of_ts=None) -> dict[int, dict]:
    ctx = build_context(candles, symbol, engine, schema=schema, smc_config=smc_config, ml_source=ml_source,
                        as_of_ts=as_of_ts)
    return {d.as_of_ts: d.to_dict() for d in run_history(ctx, engine, start_ms=start_ms)}


def _close_times(candles, engine, start_ms) -> np.ndarray:
    base = candles[engine.config.base_timeframe]
    ts = base["timestamp"].to_numpy(dtype="int64")
    if start_ms is not None:
        ts = ts[ts >= start_ms]
    return ts + timeframe_to_ms(engine.config.base_timeframe)


def replay_check(candles: dict, symbol: str, engine, *, cuts: list[int], schema=None, smc_config=None,
                 ml_source=None, start_ms: int | None = None) -> dict:
    """``cuts``: positions (into the base candles from ``start_ms``) to cut at."""
    t0 = time.perf_counter()
    full = _series(candles, symbol, engine, schema=schema, smc_config=smc_config, ml_source=ml_source,
                   start_ms=start_ms)
    closes = _close_times(candles, engine, start_ms)
    mismatches, bad, compared = 0, [], 0
    for j in cuts:
        T = int(closes[j])
        part = _series(candles, symbol, engine, schema=schema, smc_config=smc_config, ml_source=ml_source,
                       start_ms=start_ms, as_of_ts=T)
        for t, d in part.items():
            compared += 1
            if full.get(t) != d:
                mismatches += 1
                bad.append(j)
                break
    return {"check": "replay", "cuts_checked": len(cuts), "decisions_compared": compared, "mismatches": mismatches,
            "mismatch_cuts": bad[:10], "actionable_in_full": sum(1 for d in full.values()
                                                                 if d["signal"] and d["signal"]["direction"] != "HOLD"),
            "seconds": round(time.perf_counter() - t0, 2)}


def _perturb_after(candles: dict, T: int, rng) -> dict:
    out = {}
    for tf, df in candles.items():
        df = df.copy()
        late = (df["timestamp"].to_numpy(dtype="int64") + timeframe_to_ms(tf)) > T
        n = int(late.sum())
        if n:
            k = rng.uniform(0.85, 1.15, n)
            for col in ("open", "high", "low", "close"):
                df.loc[late, col] = df.loc[late, col].to_numpy() * k
            df.loc[late, "volume"] = df.loc[late, "volume"].to_numpy() * rng.uniform(0.2, 5.0, n)
        out[tf] = df
    return out


def perturb_check(candles: dict, symbol: str, engine, *, cuts: list[int], schema=None, smc_config=None,
                  ml_source=None, start_ms: int | None = None, seed: int = 0) -> dict:
    t0 = time.perf_counter()
    rng = np.random.default_rng(seed)
    full = _series(candles, symbol, engine, schema=schema, smc_config=smc_config, ml_source=ml_source,
                   start_ms=start_ms)
    closes = _close_times(candles, engine, start_ms)
    mismatches, bad, compared = 0, [], 0
    for j in cuts:
        T = int(closes[j])
        alt = _series(_perturb_after(candles, T, rng), symbol, engine, schema=schema, smc_config=smc_config,
                      ml_source=ml_source, start_ms=start_ms)
        for t in (t for t in full if t <= T):
            compared += 1
            if alt.get(t) != full[t]:
                mismatches += 1
                bad.append(j)
                break
    return {"check": "perturb", "cuts_checked": len(cuts), "decisions_compared": compared, "mismatches": mismatches,
            "mismatch_cuts": bad[:10], "seconds": round(time.perf_counter() - t0, 2)}


def sample_cuts(n: int, count: int, seed: int = 0) -> list[int]:
    """Random cut positions in [0, n-1], always including the last two."""
    rng = np.random.default_rng(seed)
    picks = set(rng.choice(n, size=min(count, n), replace=False).tolist()) if n else set()
    return sorted(picks | {max(n - 1, 0), max(n - 2, 0)})


__all__ = ["replay_check", "perturb_check", "sample_cuts"]
