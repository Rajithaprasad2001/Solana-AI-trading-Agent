"""SMC engine: runs every detector on one symbol/timeframe and serves point-in-time views.

``SMCEngine.analyze`` processes the full candle history once. ``SMCAnalysis.as_of(t)``
then returns exactly what was knowable at time t: objects confirmed by t, with
their state (status, mitigation %, ...) as of t. Analysing only the candles
closed by t gives the identical view - this is the non-repainting contract
checked by the replay tests.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from app.smc.bars import Bars, normalize_timeframe, prepare_bars
from app.smc.config import ENGINE_VERSION, SMCConfig
from app.smc.fvg import detect_fvgs
from app.smc.liquidity import detect_liquidity
from app.smc.order_blocks import detect_order_blocks
from app.smc.premium_discount import detect_dealing_ranges, zone_of
from app.smc.structure import detect_structure
from app.smc.swings import detect_swings, tentative_swings
from app.smc.types import SMCObject

COLLECTIONS = ("swings", "structure", "fvgs", "order_blocks", "liquidity_levels",
               "liquidity_pools", "sweeps", "dealing_ranges")


@dataclass
class SMCView:
    """Everything known at ``as_of_ts`` (a close time, UTC ms)."""

    symbol: str
    timeframe: str
    as_of_ts: int
    engine_version: str
    config_id: str
    last_index: int                 # internal
    last_candle_ts: int | None      # open time of the last candle closed by as_of_ts
    last_close: float | None
    atr: float | None
    trend: str | None
    last_break: SMCObject | None
    dealing_range: SMCObject | None
    zone: dict
    objects: dict[str, list[SMCObject]] = field(default_factory=dict)
    tentative_swings: list[dict] = field(default_factory=list)

    def active(self, collection: str) -> list[SMCObject]:
        """Objects of a collection that are still valid at as_of_ts."""
        return [o for o in self.objects[collection] if o.valid_at(self.as_of_ts)]

    def to_dict(self) -> dict:
        t = self.as_of_ts
        return {
            "symbol": self.symbol, "timeframe": self.timeframe, "as_of_ts": t,
            "engine_version": self.engine_version, "config_id": self.config_id,
            "last_candle_ts": self.last_candle_ts, "last_close": self.last_close, "atr": self.atr,
            "trend": self.trend, "last_break_id": self.last_break.id if self.last_break else None,
            "dealing_range_id": self.dealing_range.id if self.dealing_range else None, "zone": self.zone,
            "objects": {name: [o.to_dict(t) for o in objs] for name, objs in self.objects.items()},
            "tentative_swings": self.tentative_swings,
        }


@dataclass
class SMCAnalysis:
    symbol: str
    timeframe: str
    config: SMCConfig
    bars: Bars
    swings: list[SMCObject]
    structure: list[SMCObject]
    fvgs: list[SMCObject]
    order_blocks: list[SMCObject]
    liquidity_levels: list[SMCObject]
    liquidity_pools: list[SMCObject]
    sweeps: list[SMCObject]
    dealing_ranges: list[SMCObject]
    runtime_ms: float = 0.0
    engine_version: str = ENGINE_VERSION

    def collections(self) -> dict[str, list[SMCObject]]:
        return {name: getattr(self, name) for name in COLLECTIONS}

    @property
    def last_close_ts(self) -> int | None:
        return self.bars.close_ts(self.bars.n - 1) if self.bars.n else None

    def as_of(self, t: int | None = None, *, include_tentative: bool = False) -> SMCView:
        """Point-in-time view. ``t`` is a UTC ms timestamp (default: the last close)."""
        bars = self.bars
        if t is None:
            t = self.last_close_ts if bars.n else 0
        j = bars.last_index_closed_by(t)
        objects = {name: [o for o in objs if o.confirmation_ts <= t] for name, objs in self.collections().items()}
        last_break = objects["structure"][-1] if objects["structure"] else None
        rng = objects["dealing_ranges"][-1] if objects["dealing_ranges"] else None
        price = float(bars.close[j]) if j >= 0 else None
        atr = float(bars.atr[j]) if j >= 0 and np.isfinite(bars.atr[j]) else None
        return SMCView(
            symbol=self.symbol, timeframe=self.timeframe, as_of_ts=int(t), engine_version=self.engine_version,
            config_id=self.config.id, last_index=j,
            last_candle_ts=int(bars.ts[j]) if j >= 0 else None, last_close=price, atr=atr,
            trend=last_break.direction if last_break else None, last_break=last_break,
            dealing_range=rng, zone=zone_of(price, rng, self.config.pd_equilibrium_band),
            objects=objects,
            tentative_swings=tentative_swings(bars, self.config, j) if include_tentative and j >= 0 else [],
        )

    def snapshot(self) -> SMCView:
        """Latest view including unconfirmed (tentative) swing candidates."""
        return self.as_of(None, include_tentative=True)

    def summary(self) -> dict:
        """Counts and final statuses, for reports."""
        end = self.last_close_ts
        out = {"symbol": self.symbol, "timeframe": self.timeframe, "engine_version": self.engine_version,
               "config_id": self.config.id, "candles": self.bars.n,
               "segments": int(self.bars.seg[-1]) + 1 if self.bars.n else 0,
               "first_ts": int(self.bars.ts[0]) if self.bars.n else None,
               "last_ts": int(self.bars.ts[-1]) if self.bars.n else None,
               "runtime_ms": round(self.runtime_ms, 1), "counts": {}}
        for name, objs in self.collections().items():
            by_type: dict[str, dict[str, int]] = {}
            for o in objs:
                key = f"{o.type}:{o.direction}" if o.direction != "neutral" else o.type
                if o.label in ("EQH", "EQL", "BSL", "SSL"):
                    key = o.label
                status = o.status_at(end)
                by_type.setdefault(key, {})
                by_type[key][status] = by_type[key].get(status, 0) + 1
            out["counts"][name] = {"total": len(objs), "by_type_and_status": by_type}
        view = self.as_of(end)
        out["latest"] = {"trend": view.trend, "last_break": view.last_break.to_dict(end) if view.last_break else None,
                         "zone": view.zone}
        return out


class SMCEngine:
    def __init__(self, config: SMCConfig | None = None) -> None:
        self.config = config or SMCConfig()

    def analyze(self, candles: pd.DataFrame, *, symbol: str, timeframe: str,
                now_ms: int | None = None) -> SMCAnalysis:
        """Analyse closed candles. ``now_ms`` drops any candle not closed by then."""
        start = time.perf_counter()
        cfg = self.config
        timeframe = normalize_timeframe(timeframe)
        bars = prepare_bars(candles, symbol, timeframe, cfg, now_ms=now_ms)
        highs, lows = detect_swings(bars, cfg)
        structure = detect_structure(bars, highs, lows, cfg)
        fvgs = detect_fvgs(bars, cfg)
        levels, pools, sweeps = detect_liquidity(bars, highs, lows, cfg)
        order_blocks = detect_order_blocks(bars, structure, {s.id: s for s in highs + lows}, fvgs, sweeps, cfg)
        ranges = detect_dealing_ranges(bars, highs, lows, cfg)
        swings = sorted(highs + lows, key=lambda s: (s.confirm_index, s.type))
        return SMCAnalysis(
            symbol=symbol, timeframe=timeframe, config=cfg, bars=bars, swings=swings, structure=structure,
            fvgs=fvgs, order_blocks=order_blocks, liquidity_levels=levels, liquidity_pools=pools,
            sweeps=sweeps, dealing_ranges=ranges, runtime_ms=(time.perf_counter() - start) * 1000.0,
        )
