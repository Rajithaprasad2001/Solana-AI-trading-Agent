"""Multi-timeframe SMC - rules M1-M4 in docs/SMC_RULES.md.

M1 every timeframe is analysed on its own closed candles by the same engine;
   timeframes are never merged before detection.
M2 at time t, a timeframe contributes only objects with confirmation_ts <= t and
   its state after the last candle CLOSED by t. A higher-timeframe (HTF) candle
   that is still open at t (open time T with T + htf > t) is never used.
M3 per-candle alignment onto a base timeframe reuses
   app.features.multitimeframe.align_context: the base candle opened at t
   (decided at its close t + base) may use the HTF candle T only if
   T + htf <= t + base. A missing HTF candle gives "unknown" (NaN), never a
   stale value.
M4 supported timeframes: 5m, 15m, 1h, 4h, 1d ("1D"); every context timeframe
   must be strictly higher than the base timeframe.

``view_at`` (object filtering) and ``alignment_frame`` (align_context) are two
independent implementations of the same rule; the tests check they agree.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from app.data.timeframes import SUPPORTED_TIMEFRAMES, timeframe_to_ms
from app.features.multitimeframe import align_context
from app.smc.bars import normalize_timeframe
from app.smc.engine import SMCAnalysis, SMCView
from app.smc.premium_discount import zone_of
from app.smc.types import BEARISH, BULLISH

TREND_CODE = {BULLISH: 1, BEARISH: -1}
# last structure break: +-1 BOS, +-2 CHoCH (sign = direction), 0 none yet
BREAK_CODE = {("bos", BULLISH): 1, ("choch", BULLISH): 2, ("bos", BEARISH): -1, ("choch", BEARISH): -2}
STATE_COLUMNS = ("trend", "last_break", "range_high", "range_low", "equilibrium")


def state_frame(analysis: SMCAnalysis) -> pd.DataFrame:
    """Market-structure state after each candle's close, one row per candle.

    Row i uses only objects with confirm_index <= i, i.e. candles 0..i.
    ``timestamp`` is the candle OPEN time (the convention align_context expects).
    """
    bars = analysis.bars
    idx = np.arange(bars.n)

    trend = np.zeros(bars.n)
    last_break = np.zeros(bars.n)
    if analysis.structure:
        ci = np.array([b.confirm_index for b in analysis.structure], dtype="int64")
        pos = np.searchsorted(ci, idx, side="right") - 1
        has = pos >= 0
        trend[has] = np.array([TREND_CODE[b.direction] for b in analysis.structure])[pos[has]]
        last_break[has] = np.array([BREAK_CODE[(b.type, b.direction)] for b in analysis.structure])[pos[has]]

    high = np.full(bars.n, np.nan)
    low = np.full(bars.n, np.nan)
    if analysis.dealing_ranges:
        rng = analysis.dealing_ranges
        ci = np.array([r.confirm_index for r in rng], dtype="int64")
        pos = np.searchsorted(ci, idx, side="right") - 1
        has = pos >= 0
        valid = np.array([bool(r.meta["valid"]) for r in rng])
        rh = np.where(valid, [r.upper for r in rng], np.nan)
        rl = np.where(valid, [r.lower for r in rng], np.nan)
        high[has], low[has] = rh[pos[has]], rl[pos[has]]

    return pd.DataFrame({"timestamp": bars.ts.copy(), "trend": trend, "last_break": last_break,
                         "range_high": high, "range_low": low, "equilibrium": (high + low) / 2.0})


def align_state(base_timestamps, base_timeframe: str, htf: SMCAnalysis) -> pd.DataFrame:
    """M3: the HTF state known at the close of each base candle (+ the HTF source candle)."""
    return align_context(base_timestamps, base_timeframe, state_frame(htf), htf.timeframe,
                         include_source=True)


def _sign(direction: str | None) -> int:
    return TREND_CODE.get(direction or "", 0)


@dataclass
class MultiTimeframeSMC:
    base_timeframe: str
    analyses: dict[str, SMCAnalysis]   # every timeframe, base included

    def __post_init__(self) -> None:
        self.base_timeframe = normalize_timeframe(self.base_timeframe)
        self.analyses = {normalize_timeframe(tf): a for tf, a in self.analyses.items()}
        if self.base_timeframe not in self.analyses:
            raise ValueError(f"no analysis for the base timeframe {self.base_timeframe}")
        symbols = {a.symbol for a in self.analyses.values()}
        if len(symbols) != 1:
            raise ValueError(f"analyses must share one symbol, got {sorted(symbols)}")
        base_ms = timeframe_to_ms(self.base_timeframe)
        for tf, a in self.analyses.items():
            if a.timeframe != tf:
                raise ValueError(f"analysis under key {tf} is for timeframe {a.timeframe}")
            if tf != self.base_timeframe and timeframe_to_ms(tf) <= base_ms:
                raise ValueError(f"context timeframe {tf} is not higher than the base {self.base_timeframe}")

    @property
    def symbol(self) -> str:
        return self.base.symbol

    @property
    def base(self) -> SMCAnalysis:
        return self.analyses[self.base_timeframe]

    @property
    def higher_timeframes(self) -> list[str]:
        return sorted((tf for tf in self.analyses if tf != self.base_timeframe), key=SUPPORTED_TIMEFRAMES.get)

    # ------------------------------------------------------------ point in time

    def view_at(self, t: int | None = None) -> dict[str, SMCView]:
        """M2: every timeframe as of t (default: the last base close)."""
        if t is None:
            t = self.base.last_close_ts
        return {tf: a.as_of(t) for tf, a in self.analyses.items()}

    def alignment_at(self, t: int | None = None) -> dict:
        """Base trend vs each HTF trend at t, plus where the base price sits in each HTF range."""
        views = self.view_at(t)
        base = views[self.base_timeframe]
        out = {"symbol": self.symbol, "as_of_ts": base.as_of_ts, "base_timeframe": self.base_timeframe,
               "base_trend": base.trend, "base_last_close": base.last_close, "higher": {}}
        for tf in self.higher_timeframes:
            v = views[tf]
            aligned = None if base.trend is None or v.trend is None else v.trend == base.trend
            out["higher"][tf] = {
                "trend": v.trend, "aligned_with_base": aligned,
                "last_closed_candle_ts": v.last_candle_ts,
                "last_break": ({"id": v.last_break.id, "type": v.last_break.type,
                                "direction": v.last_break.direction,
                                "confirmation_ts": v.last_break.confirmation_ts} if v.last_break else None),
                "base_price_zone": zone_of(base.last_close, v.dealing_range,
                                           self.analyses[tf].config.pd_equilibrium_band),
            }
        return out

    # ----------------------------------------------------------------- per candle

    def alignment_frame(self) -> pd.DataFrame:
        """One row per base candle: base state and every HTF state known at its close (M3)."""
        base = self.base
        frame = state_frame(base)
        frame.insert(1, "close", base.bars.close)
        for tf in self.higher_timeframes:
            aligned = align_state(frame["timestamp"], self.base_timeframe, self.analyses[tf])
            for col in STATE_COLUMNS:
                frame[f"{tf}_{col}"] = aligned[col].to_numpy()
            frame[f"{tf}_source_ts"] = aligned["_source_open_ms"].to_numpy()
        return frame

    def alignment_summary(self) -> dict:
        """Descriptive statistics only (how often the timeframes agree) - not a performance measure."""
        frame = self.alignment_frame()
        base_trend = frame["trend"].to_numpy()
        out: dict = {"symbol": self.symbol, "base_timeframe": self.base_timeframe,
                     "base_candles": int(len(frame)),
                     "base_trend_defined_pct": _pct((base_trend != 0).sum(), len(frame)),
                     "higher": {}}
        breaks = self.base.structure
        rows = np.array([b.confirm_index for b in breaks], dtype="int64")
        signs = np.array([_sign(b.direction) for b in breaks])
        kinds = np.array([b.type for b in breaks])
        for tf in self.higher_timeframes:
            htf_trend = frame[f"{tf}_trend"].to_numpy()
            known = np.isfinite(htf_trend)
            both = known & (base_trend != 0) & (htf_trend != 0)
            agree = both & (base_trend == htf_trend)
            entry = {
                "htf_state_known_pct": _pct(known.sum(), len(frame)),
                "both_trends_defined": int(both.sum()),
                "trend_agreement_pct": _pct(agree.sum(), both.sum()),
                "htf_bullish_pct": _pct((htf_trend[known] == 1).sum(), known.sum()),
                "htf_bearish_pct": _pct((htf_trend[known] == -1).sum(), known.sum()),
                "base_breaks": {},
            }
            if breaks:
                at = htf_trend[rows]
                for kind in ("bos", "choch"):
                    sel = kinds == kind
                    defined = sel & np.isfinite(at) & (at != 0)
                    with_htf = defined & (at == signs)
                    entry["base_breaks"][kind] = {
                        "total": int(sel.sum()), "htf_trend_defined": int(defined.sum()),
                        "in_htf_trend_direction": int(with_htf.sum()),
                        "in_htf_trend_direction_pct": _pct(with_htf.sum(), defined.sum()),
                    }
            out["higher"][tf] = entry
        return out


def _pct(part, whole) -> float | None:
    return round(100.0 * float(part) / float(whole), 2) if whole else None
