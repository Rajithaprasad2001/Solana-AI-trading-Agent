"""Execution model E1-E11: next-candle fills, slippage, fees, gaps, targets, ambiguity, limits, liquidity."""

from decimal import Decimal

import pytest

from app.backtest.config import BacktestConfig
from app.backtest.events import ChronologyError
from app.backtest.execution import exit_hits
from app.risk.money import D
from tests.backtest.helpers import H, T0, candle, flat, kinds, run, signal, sim

F, SIN, SSTOP, STP = D("0.001"), D("0.0005"), D("0.001"), D("0.0005")


def test_signal_at_close_fills_at_next_open_never_the_same_close():
    s = sim()
    sig = signal(0)
    s.on_candle(candle(0, 99, 100.2, 98.8, 100), sig)
    assert not kinds(s, "order_filled") and len(s.pending) == 1       # nothing filled on the signal candle
    sub = kinds(s, "order_submitted")[0]
    assert sub.ts == T0 + H and sub.data["fill_not_before"] == T0 + H
    s.on_candle(candle(1, 100.3, 100.5, 100.1, 100.4), None)
    fill = kinds(s, "order_filled")[0]
    assert fill.ts == T0 + H                                            # the OPEN of the next candle
    assert D(fill.data["market_price"]) == D("100.3")
    assert D(fill.data["price"]) == D("100.3") * (1 + SIN)              # adverse entry slippage
    assert D(fill.data["fee"]) == D(fill.data["quantity"]) * D(fill.data["price"]) * F


def test_signal_must_be_stamped_at_the_candle_close():
    s = sim()
    with pytest.raises(ChronologyError):
        s.on_candle(flat(0), signal(1))                                 # a signal from the future
    with pytest.raises(ChronologyError):
        s2 = sim()
        s2.on_candle(flat(1), None)
        s2.on_candle(flat(0), None)                                     # time going backwards


def _open_long(stop=98.0, tp=104.0, **cfg):
    s = sim(**cfg)
    s.on_candle(flat(0), signal(0, stop=stop, tp=tp))
    s.on_candle(flat(1), None)                                         # fills at 100 (open of candle 1)
    assert len(s.account.positions) == 1
    return s, next(iter(s.account.positions.values()))


def test_stop_inside_candle_fills_at_stop_with_stop_slippage():
    s, pos = _open_long()
    s.on_candle(candle(2, 99.5, 99.6, 97.5, 98.5), None)
    ev = kinds(s, "stop_loss")[0]
    assert ev.ts == T0 + 3 * H and ev.data["intrabar"] and not ev.data["gap"]
    assert D(ev.data["price"]) == D("98") * (1 - SSTOP)
    tr = s.closed_trades[0]
    assert D(tr["r_multiple"]) == pytest.approx(D(-1), abs=D("0.001"))  # sized so a stop costs 1R incl. costs


def test_gap_through_stop_fills_at_the_open_worse_than_the_stop():
    s, pos = _open_long()
    s.on_candle(candle(2, 96.0, 96.5, 95.0, 96.2), None)               # opens below the 98 stop
    ev = kinds(s, "stop_loss")[0]
    assert ev.ts == T0 + 2 * H and ev.data["gap"]
    assert D(ev.data["price"]) == D("96") * (1 - SSTOP)
    assert D(s.closed_trades[0]["r_multiple"]) < -1                    # a gap can lose more than 1R
    assert s.stats["stop_gaps"] == 1


def test_take_profit_needs_a_trade_through_and_never_fills_better():
    s, pos = _open_long(tp=104.0)
    s.on_candle(candle(2, 100, 104.0, 99.9, 103.5), None)              # touches 104 exactly: no fill
    assert not kinds(s, "take_profit")
    s.on_candle(candle(3, 103.5, 104.01, 103.0, 103.8), None)          # trades through by one tick
    ev = kinds(s, "take_profit")[0]
    assert D(ev.data["price"]) == D("104") * (1 - STP)


def test_gap_above_target_fills_at_target_not_at_the_better_open():
    s, pos = _open_long(tp=104.0)
    s.on_candle(candle(2, 106, 107, 105.5, 106.5), None)
    ev = kinds(s, "take_profit")[0]
    assert ev.data["at_open"] and D(ev.data["price"]) == D("104") * (1 - STP)


def test_stop_and_target_in_the_same_candle_assumes_the_stop():
    s, pos = _open_long(tp=104.0)
    s.on_candle(candle(2, 100, 105, 97, 101), None)                    # both touched, order unknown
    assert kinds(s, "stop_loss") and not kinds(s, "take_profit")
    assert kinds(s, "stop_loss")[0].data["ambiguous"]
    assert s.stats["ambiguous_stop_and_target"] == 1
    assert D(s.closed_trades[0]["net_pnl"]) < 0                        # never the profitable outcome


def test_short_mirrors_long_in_futures():
    s = sim(mode="futures")
    s.on_candle(flat(0), signal(0, side="SELL", stop=102.0, tp=96.0))
    s.on_candle(flat(1), None)
    fill = kinds(s, "order_filled")[0]
    assert D(fill.data["price"]) == D("100") * (1 - SIN)                # a SELL receives less
    s.on_candle(candle(2, 100, 102.5, 99.9, 101), None)
    ev = kinds(s, "stop_loss")[0]
    assert D(ev.data["price"]) == D("102") * (1 + SSTOP)               # buying back costs more


@pytest.mark.parametrize("open_price, code", [(97.5, "stop_breached_before_fill"),
                                              (104.5, "target_reached_before_fill"),
                                              (101.5, "entry_price_deviation_at_fill")])
def test_entry_rejected_when_the_open_invalidates_the_trade(open_price, code):
    s = sim()
    s.on_candle(flat(0), signal(0, stop=98.0, tp=104.0))
    s.on_candle(candle(1, open_price, open_price + 0.1, open_price - 0.1, open_price), None)
    assert not s.account.positions
    assert kinds(s, "order_rejected")[0].data["code"] == code


def test_expired_signal_is_not_filled_after_a_data_gap():
    s = sim()
    s.on_candle(flat(0), signal(0, expiry_bars=1))
    s.on_candle(flat(5), None)                                         # next candle arrives 4 h later
    assert kinds(s, "order_rejected")[0].data["code"] == "signal_expired_before_fill"


def test_partial_fill_is_capped_by_previous_candle_volume():
    s = sim()
    s.on_candle(flat(0, v=2000), signal(0))                            # 1% of 2000 = 20 units fillable
    s.on_candle(flat(1), None)
    fill = kinds(s, "order_filled")[0]
    assert fill.data["partial"] and D(fill.data["quantity"]) == D(20)
    pos = next(iter(s.account.positions.values()))
    assert pos.targets[0]["quantity"] == D(20) and pos.planned_risk < D(100)


def test_too_little_liquidity_rejects():
    s = sim()
    s.on_candle(flat(0, v="0.05"), signal(0))
    s.on_candle(flat(1), None)
    assert kinds(s, "order_rejected")[0].data["code"] == "insufficient_liquidity"


def test_limit_entry_fills_on_trade_through_and_cannot_take_profit_in_that_candle():
    s = sim(entry_order_type="limit")
    s.on_candle(flat(0), signal(0, entry=100.0, stop=98.0, tp=104.0))
    s.on_candle(candle(1, 100.5, 101, 100.2, 100.8), None)             # never reaches 100: pending
    assert len(s.pending) == 1
    s.on_candle(candle(2, 100.8, 105, 99.5, 104.5), None)              # trades through 100 and 104
    fill = kinds(s, "order_filled")[0]
    assert D(fill.data["price"]) == D(100) and fill.data["intrabar"]   # at the limit, no slippage
    assert not kinds(s, "take_profit") and len(s.account.positions) == 1


def test_limit_entry_expires_with_the_signal():
    s = sim(entry_order_type="limit")
    s.on_candle(flat(0), signal(0, expiry_bars=2))
    for i in range(1, 5):
        s.on_candle(candle(i, 101, 101.5, 100.5, 101), None)
    assert kinds(s, "order_cancelled")[0].data["code"] == "limit_expired"


def test_exit_hits_unit_rules():
    cfg = BacktestConfig()
    tick = Decimal("0.01")
    tg = [{"price": D(104), "quantity": D(10)}]
    hits = exit_hits("BUY", D(10), D(98), tg, None, candle(0, 100, 103, 99, 102), cfg, tick)
    assert hits == []                                                  # nothing touched
    hits = exit_hits("BUY", D(10), D(98), tg, D(60), candle(0, 55, 56, 50, 55), cfg, tick)
    assert hits[0].kind == "liquidation"                               # gap through stop and liquidation
