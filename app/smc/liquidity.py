"""Liquidity: levels, equal highs/lows pools, sweeps - rules L1-L6 in docs/SMC_RULES.md.

L1 every confirmed swing high is a buy-side liquidity level (BSL), every
   confirmed swing low a sell-side level (SSL); created at the swing's
   confirmation.
L2 equal highs (EQH): when swing high s_j is confirmed, the most recent earlier
   swing high s_i (within eq_lookback_swings swings and eq_max_bars bars) with
   |P_i - P_j| <= eq_tolerance_atr * ATR[confirmation of s_j] and no high
   between the two pivots above max(P_i, P_j) forms a pool at max(P_i, P_j).
   If s_i is the last member of a pool that is still active, that pool is
   extended: a new pool with one more member replaces it ("superseded").
   Equal lows (EQL) mirror this with min / lows.
L3 after creation, the first candle that trades beyond a level decides its fate
   (buy side shown; sell side mirrors):
   - close > level                                  -> "broken" (breakout)
   - else high > level + sweep_min_excursion_atr*ATR -> "swept"  (liquidity sweep)
   - a poke of less than the excursion with the close back inside is ignored.
L4 sweeps of buy-side liquidity are BEARISH sweeps, of sell-side liquidity
   BULLISH sweeps; all levels/pools swept on one candle form one sweep event,
   confirmed at that candle's close (delay 0).
L5 levels/pools still active after liquidity_max_age_bars bars expire.
L6 while ATR is in warm-up no pools are formed and the sweep excursion is 0.
"""

from __future__ import annotations

from collections import defaultdict

import numpy as np

from app.smc.bars import Bars
from app.smc.config import SMCConfig
from app.smc.scan import expires_at, first_true, window_stop
from app.smc.types import BEARISH, BULLISH, NEUTRAL, SMCObject, Transition, make_id

BUY, SELL = "buy_side", "sell_side"


def _taken(bars: Bars, cfg: SMCConfig, level: float, side: str, created: int, exc: np.ndarray,
           until: int | None = None) -> tuple[list[Transition], int]:
    """L3 + L5: first break/sweep after ``created`` (optionally only up to bar ``until``)."""
    stop = window_stop(created, cfg.liquidity_max_age_bars, bars.n)
    if until is not None:
        stop = min(stop, until + 1)
    h, lo, c = bars.high, bars.low, bars.close
    if side == BUY:
        hit = first_true(lambda a, b: (c[a:b] > level) | (h[a:b] > level + exc[a:b]), created + 1, stop)
        status = ("broken" if c[hit] > level else "swept") if hit >= 0 else None
    else:
        hit = first_true(lambda a, b: (c[a:b] < level) | (lo[a:b] < level - exc[a:b]), created + 1, stop)
        status = ("broken" if c[hit] < level else "swept") if hit >= 0 else None
    if hit >= 0:
        return [Transition(bars.close_ts(hit), status, None)], hit
    exp = expires_at(created, cfg.liquidity_max_age_bars, bars.n)
    if exp is not None and (until is None or exp <= until):
        return [Transition(bars.close_ts(exp), "expired", None)], exp
    return [], -1


def _levels(bars: Bars, cfg: SMCConfig, swings: list[SMCObject], side: str, exc: np.ndarray) -> list[SMCObject]:
    out = []
    for s in swings:
        transitions, _ = _taken(bars, cfg, s.upper, side, s.confirm_index, exc)
        out.append(SMCObject(
            id=make_id(bars.symbol, bars.timeframe, "bsl" if side == BUY else "ssl", s.detection_ts),
            type="liquidity_level", symbol=bars.symbol, timeframe=bars.timeframe, direction=NEUTRAL,
            detection_ts=s.detection_ts, confirmation_ts=s.confirmation_ts, upper=s.upper, lower=s.upper,
            initial_status="active", label="BSL" if side == BUY else "SSL", transitions=transitions,
            anchor_index=s.anchor_index, confirm_index=s.confirm_index,
            meta={"side": side, "swing_id": s.id, "touches": 1,
                  "confirmation_delay_bars": s.meta["confirmation_delay_bars"]},
        ))
    return out


def _pools(bars: Bars, cfg: SMCConfig, swings: list[SMCObject], side: str, exc: np.ndarray) -> list[SMCObject]:
    buy = side == BUY
    pools: list[SMCObject] = []
    members_of: dict[str, list[SMCObject]] = {}
    pool_by_last_member: dict[str, SMCObject] = {}
    superseded: set[str] = set()

    for j, sj in enumerate(swings):
        cj = sj.confirm_index
        tol = cfg.eq_tolerance_atr * bars.atr[cj]
        if not np.isfinite(tol):
            continue  # L6
        match = None
        for si in reversed(swings[max(0, j - cfg.eq_lookback_swings):j]):
            if sj.anchor_index - si.anchor_index > cfg.eq_max_bars:
                break
            if abs(si.upper - sj.upper) > tol:
                continue
            level = max(si.upper, sj.upper) if buy else min(si.upper, sj.upper)
            between = slice(si.anchor_index + 1, sj.anchor_index)
            if sj.anchor_index - si.anchor_index > 1:
                if buy and bars.high[between].max() > level:
                    continue
                if not buy and bars.low[between].min() < level:
                    continue
            match = si
            break
        if match is None:
            continue

        members = [match, sj]
        previous = pool_by_last_member.get(match.id)
        if previous is not None:
            _, hit = _taken(bars, cfg, previous.upper, side, previous.confirm_index, exc, until=cj)
            if hit < 0:  # still active at cj -> extend
                members = members_of[previous.id] + [sj]
                previous.transitions = [Transition(bars.close_ts(cj), "superseded", None)]
                superseded.add(previous.id)
        level = max(m.upper for m in members) if buy else min(m.upper for m in members)
        first = members[0]
        pool = SMCObject(
            id=make_id(bars.symbol, bars.timeframe, "eqh" if buy else "eql", first.detection_ts, sj.detection_ts),
            type="liquidity_pool", symbol=bars.symbol, timeframe=bars.timeframe, direction=NEUTRAL,
            detection_ts=first.detection_ts, confirmation_ts=sj.confirmation_ts, upper=level, lower=level,
            initial_status="active", label="EQH" if buy else "EQL",
            anchor_index=first.anchor_index, confirm_index=cj,
            meta={"side": side, "touches": len(members), "tolerance": float(tol), "atr": float(bars.atr[cj]),
                  "members": [{"id": m.id, "ts": m.detection_ts, "price": m.upper} for m in members],
                  "confirmation_delay_bars": cj - first.anchor_index},
        )
        pools.append(pool)
        members_of[pool.id] = members
        pool_by_last_member[sj.id] = pool

    for pool in pools:
        if pool.id not in superseded:
            pool.transitions, _ = _taken(bars, cfg, pool.upper, side, pool.confirm_index, exc)
    return pools


def _sweeps(bars: Bars, objects: list[SMCObject]) -> list[SMCObject]:
    groups: dict[tuple[int, str], list[SMCObject]] = defaultdict(list)
    for o in objects:
        for tr in o.transitions:
            if tr.status == "swept":
                groups[(tr.ts, o.meta["side"])].append(o)
    out = []
    for (ts, side), group in sorted(groups.items()):
        k = bars.index_of_close(ts)
        buy = side == BUY
        level = max(o.upper for o in group) if buy else min(o.upper for o in group)
        extreme = float(bars.high[k] if buy else bars.low[k])
        direction = BEARISH if buy else BULLISH
        pools = [o for o in group if o.type == "liquidity_pool"]
        out.append(SMCObject(
            id=make_id(bars.symbol, bars.timeframe, "sweep", direction, int(bars.ts[k])),
            type="liquidity_sweep", symbol=bars.symbol, timeframe=bars.timeframe, direction=direction,
            detection_ts=int(bars.ts[k]), confirmation_ts=bars.close_ts(k), upper=level, lower=level,
            initial_status="confirmed", label="BSL sweep" if buy else "SSL sweep",
            anchor_index=k, confirm_index=k,
            meta={"side": side, "swept_ids": sorted(o.id for o in group), "pool_swept": bool(pools),
                  "max_touches": max((o.meta["touches"] for o in group), default=1),
                  "extreme": extreme, "close": float(bars.close[k]),
                  "excursion": (extreme - level) if buy else (level - extreme),
                  "confirmation_delay_bars": 0},
        ))
    return out


def detect_liquidity(bars: Bars, highs: list[SMCObject], lows: list[SMCObject],
                     cfg: SMCConfig) -> tuple[list[SMCObject], list[SMCObject], list[SMCObject]]:
    """Returns (levels, pools, sweeps), each sorted by confirmation."""
    exc = cfg.sweep_min_excursion_atr * np.nan_to_num(bars.atr, nan=0.0)  # L6
    levels = _levels(bars, cfg, highs, BUY, exc) + _levels(bars, cfg, lows, SELL, exc)
    pools = _pools(bars, cfg, highs, BUY, exc) + _pools(bars, cfg, lows, SELL, exc)
    sweeps = _sweeps(bars, levels + pools)
    key = lambda o: (o.confirm_index, o.id)  # noqa: E731
    return sorted(levels, key=key), sorted(pools, key=key), sorted(sweeps, key=key)
