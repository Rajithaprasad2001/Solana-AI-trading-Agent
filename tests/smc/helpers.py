"""Hand-built candle scenarios for SMC tests.

Every scenario starts with PREAMBLE flat candles (open=close=100, high=100.5,
low=99.5). No swing can form there (the pivot rule is strict on the left), ATR
settles at exactly 1.0 and the volume ratio is 1.0, so the expected values in
the tests can be derived by hand. Row r of a scenario is bar PREAMBLE + r.
Rows are (open, high, low, close).
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from app.data.timeframes import timeframe_to_ms
from app.smc import SMCConfig, SMCEngine

T0 = 1_735_689_600_000  # 2025-01-01T00:00:00Z, aligned to every supported timeframe
PREAMBLE = 50
FLAT = (100.0, 100.5, 99.5, 100.0)
SYMBOL = "SOL/USDT"
SMALL = SMCConfig(swing_left=2, swing_right=2)


def candles(rows, timeframe: str = "1h", preamble: int = PREAMBLE, start_ms: int = T0,
            volume: float = 1000.0) -> pd.DataFrame:
    arr = np.array([FLAT] * preamble + [tuple(r) for r in rows], dtype=float)
    step = timeframe_to_ms(timeframe)
    return pd.DataFrame({
        "timestamp": start_ms + step * np.arange(len(arr), dtype="int64"),
        "open": arr[:, 0], "high": arr[:, 1], "low": arr[:, 2], "close": arr[:, 3], "volume": volume,
    })


def mirror(rows, axis: float = 100.0):
    """Reflect prices around ``axis``: bullish patterns become bearish ones."""
    return [(2 * axis - o, 2 * axis - lo, 2 * axis - h, 2 * axis - c) for o, h, lo, c in rows]


def analyze(rows, cfg: SMCConfig = SMALL, timeframe: str = "1h", **kw):
    return SMCEngine(cfg).analyze(candles(rows, timeframe, **kw), symbol=SYMBOL, timeframe=timeframe)


def bar(r: int) -> int:
    return PREAMBLE + r


def ts(r: int, timeframe: str = "1h") -> int:
    return T0 + timeframe_to_ms(timeframe) * bar(r)


def close_ts(r: int, timeframe: str = "1h") -> int:
    return ts(r, timeframe) + timeframe_to_ms(timeframe)


# ----------------------------------------------------------------- scenarios
# Swing high 104.0 (row 2), pullback of bearish candles to 101.2 (row 5),
# rally closing 104.7 above the swing high (row 7) -> bullish break.
BULL_BREAK = [
    (100.0, 101.2, 99.8, 101.0),
    (101.0, 102.6, 100.9, 102.4),
    (102.4, 104.0, 102.2, 103.6),
    (103.6, 103.8, 102.5, 102.7),
    (102.7, 102.9, 101.6, 101.8),
    (101.8, 102.0, 101.2, 101.4),
    (101.4, 102.8, 101.3, 102.6),
    (102.6, 104.9, 102.5, 104.7),
]
# ... then price returns into the bullish OB [101.2, 102.0] (row 9) and closes below it (row 10).
OB_MITIGATION = BULL_BREAK + [
    (104.7, 105.5, 103.9, 105.2),
    (105.2, 105.4, 101.8, 102.2),
    (102.2, 102.5, 100.9, 101.0),
]
# ... or the uptrend continues: HH 106.8 (row 10), HL 104.2 (row 12), close 107.1 (row 14) -> BOS.
BOS_CONTINUATION = BULL_BREAK + [
    (104.7, 105.5, 103.9, 105.2),
    (105.2, 106.5, 105.0, 106.3),
    (106.3, 106.8, 105.6, 105.8),
    (105.8, 106.0, 104.9, 105.1),
    (105.1, 105.3, 104.2, 104.4),
    (104.4, 105.6, 104.3, 105.4),
    (105.4, 107.3, 105.3, 107.1),
]
# Bearish break first (mirror of BULL_BREAK), then a close above the lower high 98.8 -> bullish CHoCH.
CHOCH_BULL = mirror(BULL_BREAK) + [
    (95.3, 95.6, 94.5, 94.8),
    (94.8, 96.0, 94.6, 95.9),
    (95.9, 97.5, 95.7, 97.3),
    (97.3, 99.2, 97.1, 99.0),
]
# Swing highs 103.0 (row 2) and 103.05 (row 6) -> equal highs; row 10 wicks to 103.3
# and closes back at 102.8 -> bearish sweep of buy-side liquidity.
EQH_SWEEP = [
    (100.0, 101.5, 99.9, 101.3),
    (101.3, 102.4, 101.2, 102.2),
    (102.2, 103.0, 102.0, 102.6),
    (102.6, 102.7, 101.6, 101.8),
    (101.8, 101.9, 101.0, 101.2),
    (101.2, 102.3, 101.1, 102.1),
    (102.1, 103.05, 101.9, 102.5),
    (102.5, 102.6, 101.7, 101.9),
    (101.9, 102.0, 101.3, 101.5),
    (101.5, 102.5, 101.4, 102.4),
    (102.4, 103.3, 102.3, 102.8),
]
# Same, but row 10 closes above the equal highs -> breakout (not a sweep).
EQH_BREAKOUT = EQH_SWEEP[:10] + [(102.4, 103.6, 102.3, 103.4)]
# Bullish FVG [100.4, 101.0] (rows 0-2), 50% mitigated (row 4), fully mitigated (row 5).
FVG_BULL = [
    (100.0, 100.4, 99.6, 100.2),
    (100.2, 103.0, 100.1, 102.8),
    (102.8, 103.6, 101.0, 103.4),
    (103.4, 103.8, 102.0, 103.0),
    (103.0, 103.2, 100.7, 101.5),
    (101.5, 102.0, 100.2, 101.8),
]

ALL_SCENARIOS = {
    "bull_break": BULL_BREAK, "ob_mitigation": OB_MITIGATION, "bos_continuation": BOS_CONTINUATION,
    "choch_bull": CHOCH_BULL, "choch_bear": mirror(CHOCH_BULL), "eqh_sweep": EQH_SWEEP,
    "eql_sweep": mirror(EQH_SWEEP), "eqh_breakout": EQH_BREAKOUT, "fvg_bull": FVG_BULL,
    "fvg_bear": mirror(FVG_BULL),
}


def one(objs, **match):
    """The single object whose attributes match (fails loudly otherwise)."""
    found = [o for o in objs if all(getattr(o, k) == v for k, v in match.items())]
    assert len(found) == 1, f"expected exactly one match for {match}, got {len(found)}"
    return found[0]
