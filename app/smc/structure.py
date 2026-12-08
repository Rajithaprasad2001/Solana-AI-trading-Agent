"""Break of Structure / Change of Character - rules B1-B5 in docs/SMC_RULES.md.

B1 reference levels: the most recently CONFIRMED swing high (bullish reference)
   and swing low (bearish reference). A newer confirmed swing of the same kind
   replaces the reference, broken or not.
B2 at each candle close, breaks are checked against references confirmed at an
   EARLIER close (a swing cannot be broken by its own confirmation candle).
B3 bullish break: close > reference high ("close" mode; "wick" mode: high >).
   bearish break: close < reference low. Each swing can be broken only once.
B4 a break against the current trend is a CHoCH; a break with the trend, or the
   first break of the series (trend undefined), is a BOS. The trend becomes the
   break's direction.
B5 confirmed at the close of the break candle (delay 0). If a bullish and a
   bearish break fall on the same candle (only possible when the latest swing
   low is above the latest swing high), the bullish one is processed first.
"""

from __future__ import annotations

from app.smc.bars import Bars
from app.smc.config import SMCConfig
from app.smc.scan import first_true
from app.smc.types import BEARISH, BULLISH, SMCObject, make_id


def detect_structure(bars: Bars, highs: list[SMCObject], lows: list[SMCObject], cfg: SMCConfig) -> list[SMCObject]:
    up_src = bars.close if cfg.break_mode == "close" else bars.high
    down_src = bars.close if cfg.break_mode == "close" else bars.low

    candidates: list[tuple[int, int, SMCObject]] = []
    for side, swings in ((0, highs), (1, lows)):
        for n, swing in enumerate(swings):
            start = swing.confirm_index + 1
            # the swing stays the reference until the next swing of its kind is confirmed (inclusive, B2)
            end = swings[n + 1].confirm_index if n + 1 < len(swings) else bars.n - 1
            if start > end:
                continue
            level = swing.upper
            if side == 0:
                hit = first_true(lambda a, b: up_src[a:b] > level, start, end + 1)
            else:
                hit = first_true(lambda a, b: down_src[a:b] < level, start, end + 1)
            if hit >= 0:
                candidates.append((hit, side, swing))
    candidates.sort(key=lambda x: (x[0], x[1]))

    out: list[SMCObject] = []
    trend: str | None = None
    for k, side, swing in candidates:
        direction = BULLISH if side == 0 else BEARISH
        kind = "choch" if trend is not None and trend != direction else "bos"
        src = up_src if side == 0 else down_src
        out.append(SMCObject(
            id=make_id(bars.symbol, bars.timeframe, "break", direction, swing.detection_ts),
            type=kind, symbol=bars.symbol, timeframe=bars.timeframe, direction=direction,
            detection_ts=int(bars.ts[k]), confirmation_ts=bars.close_ts(k),
            upper=swing.upper, lower=swing.upper, initial_status="confirmed",
            label="CHoCH" if kind == "choch" else "BOS",
            anchor_index=k, confirm_index=k,
            meta={"swing_id": swing.id, "swing_ts": swing.detection_ts, "swing_label": swing.label,
                  "break_mode": cfg.break_mode, "break_price": float(src[k]), "trend_before": trend,
                  "first_break": trend is None, "confirmation_delay_bars": 0},
        ))
        trend = direction
    return out
