"""SMCService: connects the market data service to the SMC engine.

Candles come only from MarketDataService (closed, validated candles). Every
analysis also drops any candle not closed by ``as_of`` (default: now), so a
historical or live request can never see a still-forming candle on any
timeframe. Analysis only - nothing here creates orders.
"""

from __future__ import annotations

import pandas as pd

from app.data.service import MarketDataService
from app.data.timeframes import timeframe_to_ms
from app.smc.chart import chart_objects
from app.smc.config import SMCConfig
from app.smc.confluence import ConfluenceConfig, confluence_report
from app.smc.engine import SMCAnalysis, SMCEngine
from app.smc.mtf import MultiTimeframeSMC, normalize_timeframe


class SMCDataUnavailable(RuntimeError):
    pass


class SMCService:
    def __init__(self, data: MarketDataService, config: SMCConfig | None = None,
                 confluence: ConfluenceConfig | None = None) -> None:
        self.data = data
        self.engine = SMCEngine(config)
        self.confluence = confluence or ConfluenceConfig()

    @property
    def config(self) -> SMCConfig:
        return self.engine.config

    def candles(self, symbol: str, timeframe: str, *, as_of: int | None = None, limit: int | None = None,
                refresh: bool = False) -> tuple[pd.DataFrame, int]:
        """Cached candles CLOSED by ``as_of`` (default now); returns (candles, as_of)."""
        tf = normalize_timeframe(timeframe)
        if refresh:
            self.data.update(symbol, tf)
        now = self.data.source.now_ms() if as_of is None else int(as_of)
        end_open = now - timeframe_to_ms(tf) + 1   # open time + step <= now
        return self.data.get_candles(symbol, tf, end_ms=end_open, limit=limit), now

    def analyze(self, symbol: str, timeframe: str, *, as_of: int | None = None, limit: int | None = None,
                refresh: bool = False) -> SMCAnalysis:
        tf = normalize_timeframe(timeframe)
        candles, now = self.candles(symbol, tf, as_of=as_of, limit=limit, refresh=refresh)
        if candles.empty:
            raise SMCDataUnavailable(
                f"no closed {tf} candles cached for {symbol}; run: python -m app.data backfill --timeframe {tf}")
        return self.engine.analyze(candles, symbol=symbol, timeframe=tf, now_ms=now)

    def multi(self, symbol: str, base_timeframe: str, higher_timeframes: list[str], *, as_of: int | None = None,
              limit: int | None = None, refresh: bool = False) -> MultiTimeframeSMC:
        """Each timeframe analysed separately (``limit`` = max candles per timeframe)."""
        tfs = [normalize_timeframe(base_timeframe)] + [normalize_timeframe(t) for t in higher_timeframes]
        now = self.data.source.now_ms() if as_of is None else int(as_of)
        analyses = {tf: self.analyze(symbol, tf, as_of=now, limit=limit, refresh=refresh) for tf in tfs}
        return MultiTimeframeSMC(tfs[0], analyses)

    def report(self, symbol: str, base_timeframe: str, higher_timeframes: list[str], *, as_of: int | None = None,
               limit: int | None = None, refresh: bool = False) -> dict:
        """Confluence report + timeframe alignment at the latest base close (or as of ``as_of``)."""
        mtf = self.multi(symbol, base_timeframe, higher_timeframes, as_of=as_of, limit=limit, refresh=refresh)
        t = mtf.base.last_close_ts
        views = mtf.view_at(t)
        report = confluence_report(views[mtf.base_timeframe], {tf: views[tf] for tf in mtf.higher_timeframes},
                                   self.confluence)
        now = self.data.source.now_ms() if as_of is None else int(as_of)
        step = timeframe_to_ms(mtf.base_timeframe)
        report["alignment"] = mtf.alignment_at(t)
        report["data"] = {tf: {"candles": a.bars.n, "last_candle_ts": int(a.bars.ts[-1]),
                               "last_close_ts": a.last_close_ts} for tf, a in mtf.analyses.items()}
        # the latest base candle that could have closed by `now` is missing -> cache not updated
        report["data_stale"] = now - t >= step
        return report

    def chart(self, symbol: str, timeframe: str, *, as_of: int | None = None, limit: int | None = None,
              since_ts: int | None = None, active_only: bool = False, refresh: bool = False) -> dict:
        analysis = self.analyze(symbol, timeframe, as_of=as_of, limit=limit, refresh=refresh)
        view = analysis.as_of(analysis.last_close_ts, include_tentative=True)
        return {"symbol": symbol, "timeframe": analysis.timeframe, "as_of_ts": view.as_of_ts,
                "engine_version": view.engine_version, "config_id": view.config_id,
                "objects": chart_objects(view, since_ts=since_ts, active_only=active_only)}
