"""Non-repainting checks that run on any candle series (synthetic or real).

replay     analysing only the candles closed by T gives exactly the same view as
           the full-history analysis viewed as of T (T = close of cut candle j).
perturb    changing every candle AFTER cut j (prices and volumes) leaves the
           view as of T unchanged.

Both compare the complete serialised view (every object, status, transition,
mitigation %, trend, zone and the tentative swings) for equality.
"""

from __future__ import annotations

import time

import numpy as np
import pandas as pd

from app.smc.config import SMCConfig
from app.smc.engine import SMCEngine


def _view(analysis, t: int) -> dict:
    return analysis.as_of(t, include_tentative=True).to_dict()


def sample_cuts(n: int, count: int, seed: int = 0, min_index: int = 0) -> list[int]:
    """``count`` distinct cut indices in [min_index, n-2], always including the last one."""
    if n - 1 <= min_index:
        return []
    rng = np.random.default_rng(seed)
    pool = np.arange(min_index, n - 1)
    picked = rng.choice(pool, size=min(count, pool.size), replace=False)
    return sorted({int(i) for i in picked} | {n - 2})


def replay_check(candles: pd.DataFrame, *, symbol: str, timeframe: str, config: SMCConfig | None = None,
                 cuts: list[int]) -> dict:
    engine = SMCEngine(config)
    candles = candles.reset_index(drop=True)
    full = engine.analyze(candles, symbol=symbol, timeframe=timeframe)
    started = time.perf_counter()
    mismatches = []
    for j in cuts:
        t = full.bars.close_ts(j)
        part = engine.analyze(candles.iloc[: j + 1], symbol=symbol, timeframe=timeframe)
        if _view(part, t) != _view(full, t):
            mismatches.append(j)
    return {"check": "replay", "symbol": symbol, "timeframe": timeframe, "candles": len(candles),
            "cuts_checked": len(cuts), "mismatches": len(mismatches), "mismatch_cuts": mismatches[:20],
            "seconds": round(time.perf_counter() - started, 2)}


def perturb_check(candles: pd.DataFrame, *, symbol: str, timeframe: str, config: SMCConfig | None = None,
                  cuts: list[int], seed: int = 0) -> dict:
    engine = SMCEngine(config)
    candles = candles.reset_index(drop=True)
    full = engine.analyze(candles, symbol=symbol, timeframe=timeframe)
    rng = np.random.default_rng(seed)
    started = time.perf_counter()
    mismatches = []
    for j in cuts:
        t = full.bars.close_ts(j)
        changed = _perturb_after(candles, j, rng)
        other = engine.analyze(changed, symbol=symbol, timeframe=timeframe)
        if _view(other, t) != _view(full, t):
            mismatches.append(j)
    return {"check": "perturb_future", "symbol": symbol, "timeframe": timeframe, "candles": len(candles),
            "cuts_checked": len(cuts), "mismatches": len(mismatches), "mismatch_cuts": mismatches[:20],
            "seconds": round(time.perf_counter() - started, 2)}


def _perturb_after(candles: pd.DataFrame, j: int, rng: np.random.Generator) -> pd.DataFrame:
    """A different but valid future: rescale candles j+1.. by random factors."""
    out = candles.copy()
    n = len(out) - (j + 1)
    if n <= 0:
        return out
    factor = np.exp(np.cumsum(rng.normal(0, 0.02, n)))
    for col in ("open", "high", "low", "close"):
        out.loc[j + 1:, col] = out.loc[j + 1:, col].to_numpy() * factor
    out.loc[j + 1:, "high"] = out.loc[j + 1:, ["open", "high", "close"]].max(axis=1).to_numpy() * (1 + rng.uniform(0, 0.01, n))
    out.loc[j + 1:, "low"] = out.loc[j + 1:, ["open", "low", "close"]].min(axis=1).to_numpy() * (1 - rng.uniform(0, 0.01, n))
    out.loc[j + 1:, "volume"] = out.loc[j + 1:, "volume"].to_numpy() * rng.uniform(0.2, 5.0, n)
    return out
