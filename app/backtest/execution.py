"""Execution model: how orders, stops and targets fill on OHLC candles (docs/EXECUTION_MODEL.md).

Only the candle's open, high, low and close are known; the path inside the
candle is not. Every rule below picks the outcome that is never better for
the account than what could really have happened:

E1 next candle   an order created at a candle's close fills no earlier than the NEXT candle's open
E2 market entry  fill = open x (1 + entry slippage) for a BUY, open x (1 - entry slippage) for a SELL
E3 entry checks  rejected at the open if: the signal expired, the open is beyond the stop or the target,
                 the open moved more than the risk engine's max entry deviation from the entry reference,
                 the account cannot pay it, or (futures) the stop lies beyond the liquidation price
E4 liquidity     at most ``max_participation`` x the previous candle's volume fills (partial fill);
                 the rest is cancelled
E5 limit entry   fills at the open if the open is at/through the limit, else if the candle trades through
                 the limit by a tick (fill at the limit); intrabar limit fills cannot take profit in the
                 same candle, but can be stopped (unknown order -> worst case)
E6 stop gap      the open is through the stop: fill at the open x (1 - stop slippage) (long), worse than the stop
E7 stop          the low reaches the stop: fill at stop x (1 - stop slippage) (long)
E8 target        the high trades THROUGH the target by >= tp_trade_through_ticks ticks:
                 fill at target x (1 - target slippage) (long), never at a better price, even after a gap
E9 both touched  stop and target both inside one candle (no gap): the STOP is assumed first
E10 liquidation  futures: a gap through the liquidation price loses the whole isolated margin
E11 market exit  opposite signal, time exit, end of data: next open (end: last close) x (1 -/+ exit slippage)
Shorts mirror every rule.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.backtest.config import BacktestConfig
from app.risk.money import ONE, ZERO, D, floor_to
from app.risk.sizing import BUY, SELL

OPPOSITE = {BUY: SELL, SELL: BUY}


@dataclass(frozen=True)
class Candle:
    open_ts: int
    close_ts: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal

    @classmethod
    def from_row(cls, open_ts, close_ts, o, h, low, c, v) -> Candle:
        o, h, low, c, v = (D(x, n) for x, n in ((o, "open"), (h, "high"), (low, "low"), (c, "close"), (v, "volume")))
        if not (low <= min(o, c) and h >= max(o, c) and low > 0 and v >= 0):
            raise ValueError(f"inconsistent candle at {open_ts}: o={o} h={h} l={low} c={c} v={v}")
        return cls(int(open_ts), int(close_ts), o, h, low, c, v)

    def to_dict(self) -> dict:
        return {"open_ts": self.open_ts, "close_ts": self.close_ts, "open": str(self.open), "high": str(self.high),
                "low": str(self.low), "close": str(self.close), "volume": str(self.volume)}


def slip(order_side: str, price: Decimal, rate: Decimal) -> Decimal:
    """Adverse fill: a BUY pays more, a SELL receives less."""
    return price * (ONE + rate) if order_side == BUY else price * (ONE - rate)


def liquidity_cap(config: BacktestConfig, prev_volume: Decimal | None, step: Decimal) -> Decimal | None:
    if prev_volume is None:
        return None
    return floor_to(prev_volume * config.max_participation, step)


def beyond_stop(side: str, price: Decimal, stop: Decimal) -> bool:
    return price <= stop if side == BUY else price >= stop


def reached_target(side: str, price: Decimal, target: Decimal) -> bool:
    return price >= target if side == BUY else price <= target


def entry_block(side: str, open_price: Decimal, *, stop: Decimal, first_target: Decimal | None,
                entry_reference: Decimal, max_deviation: Decimal, valid_until: int | None, now: int
                ) -> tuple[str, str] | None:
    """Why a market entry may not fill at this open (E3), or None."""
    if valid_until is not None and now > valid_until:
        return "signal_expired_before_fill", f"fill time {now} is after the signal validity {valid_until}"
    if beyond_stop(side, open_price, stop):
        return "stop_breached_before_fill", f"open {open_price} is already beyond the stop {stop}"
    if first_target is not None and reached_target(side, open_price, first_target):
        return "target_reached_before_fill", f"open {open_price} is already at/beyond the target {first_target}"
    dev = abs(open_price - entry_reference) / entry_reference
    if dev > max_deviation:
        return "entry_price_deviation_at_fill", (f"open {open_price} is {dev:.3%} from the entry reference "
                                                 f"{entry_reference} (max {max_deviation:.2%})")
    return None


@dataclass(frozen=True)
class ExitHit:
    kind: str                    # stop_loss | take_profit | liquidation
    quantity: Decimal
    market_price: Decimal        # trigger level, or the open on a gap
    price: Decimal               # fill price (slippage included); liquidation: computed by the account
    at_open: bool                # True: the open gapped through the level
    ambiguous: bool = False      # stop and target both inside the candle (E9)
    target_index: int | None = None


def exit_hits(side: str, quantity: Decimal, stop: Decimal, targets: list, liquidation: Decimal | None,
              candle: Candle, config: BacktestConfig, tick: Decimal, *, allow_targets: bool = True) -> list[ExitHit]:
    """Exits of one open position on one candle, in execution order (E6-E10)."""
    long = side == BUY
    exit_side = OPPOSITE[side]
    o, hi, lo = candle.open, candle.high, candle.low
    through = tick * config.tp_trade_through_ticks
    hits: list[ExitHit] = []
    left = quantity

    # ---- at the open (gaps): certain outcomes
    if liquidation is not None and beyond_stop(side, o, liquidation) and beyond_stop(side, o, stop):
        return [ExitHit("liquidation", left, o, o, True)]
    if beyond_stop(side, o, stop):
        return [ExitHit("stop_loss", left, o, slip(exit_side, o, config.stop_slippage), True)]
    open_targets = []
    for i, t in enumerate(targets):
        if not allow_targets:
            break
        if reached_target(side, o, t["price"]):
            q = min(t["quantity"], left)
            hits.append(ExitHit("take_profit", q, t["price"], slip(exit_side, t["price"], config.target_slippage),
                                True, target_index=i))
            left -= q
        else:
            open_targets.append((i, t))
    if left <= 0:
        return hits

    # ---- inside the candle: path unknown
    stop_touched = (lo <= stop) if long else (hi >= stop)
    liq_touched = liquidation is not None and ((lo <= liquidation) if long else (hi >= liquidation))
    tp_touched = [(i, t) for i, t in open_targets
                  if allow_targets and ((hi >= t["price"] + through) if long else (lo <= t["price"] - through))]
    stop_before_liq = liquidation is None or ((stop > liquidation) if long else (stop < liquidation))
    if stop_touched and stop_before_liq:
        # E9: with a target also touched the order is unknown -> the stop first (worst case)
        hits.append(ExitHit("stop_loss", left, stop, slip(exit_side, stop, config.stop_slippage), False,
                            ambiguous=bool(tp_touched)))
        return hits
    if liq_touched:
        hits.append(ExitHit("liquidation", left, liquidation, liquidation, False, ambiguous=bool(tp_touched)))
        return hits
    for i, t in tp_touched:
        q = min(t["quantity"], left)
        if q <= 0:
            break
        hits.append(ExitHit("take_profit", q, t["price"], slip(exit_side, t["price"], config.target_slippage),
                            False, target_index=i))
        left -= q
    return hits


def limit_fill(side: str, limit: Decimal, candle: Candle, tick: Decimal) -> tuple[Decimal, bool] | None:
    """(fill price, at_open) for a limit entry on this candle (E5), or None."""
    if (side == BUY and candle.open <= limit) or (side == SELL and candle.open >= limit):
        return candle.open, True
    if (side == BUY and candle.low <= limit - tick) or (side == SELL and candle.high >= limit + tick):
        return limit, False
    return None


def market_exit_price(position_side: str, price: Decimal, config: BacktestConfig) -> Decimal:
    return slip(OPPOSITE[position_side], price, config.exit_slippage)


__all__ = ["Candle", "ExitHit", "OPPOSITE", "entry_block", "exit_hits", "limit_fill", "liquidity_cap",
           "market_exit_price", "slip", "ZERO"]
