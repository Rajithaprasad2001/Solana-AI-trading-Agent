"""Portfolio accounting, risk integration, spot/futures, look-ahead, determinism."""

from decimal import Decimal

import numpy as np
import pytest

from app.backtest.accounts import FuturesAccount, SpotAccount, check_books
from app.backtest.config import BacktestConfig
from app.backtest.engine import run_backtest
from app.backtest.strategies import BuyAndHold, HoldStrategy, Strategy, baseline_signal
from app.risk.config import Costs, InstrumentSpec, RiskConfig
from app.risk.money import D, RiskInputError
from tests.backtest.helpers import H, T0, candle, flat, frame, kinds, run, signal, sim


def _equity_identity(s):
    a = s.account
    marks = s.marks()
    bal = a.cash if a.mode == "spot" else a.wallet
    assert bal == a.initial_balance + a.realized_pnl - (
        sum((p.quantity * p.entry_price for p in a.positions.values()), D(0)) if a.mode == "spot" else 0)
    assert a.equity(marks) == a.initial_balance + a.realized_pnl + a.unrealized(marks)


def test_spot_accounting_identities_fees_and_slippage():
    s = sim()
    run(s, [flat(0), flat(1)], {T0 + H: signal(0, stop=98.0, tp=104.0)})
    _equity_identity(s)
    pos = next(iter(s.account.positions.values()))
    q = pos.quantity
    assert s.account.cash == D(10000) - q * pos.entry_price * (1 + D("0.001"))
    s.on_candle(candle(2, 100, 104.2, 99.9, 104), None)                # take profit
    _equity_identity(s)
    tr = s.closed_trades[0]
    fees = q * pos.entry_price * D("0.001") + q * D(104) * (1 - D("0.0005")) * D("0.001")
    assert D(tr["fees"]) == fees
    assert D(tr["slippage"]) == q * D(100) * D("0.0005") + q * D(104) * D("0.0005")
    assert D(tr["net_pnl"]) == D(tr["gross_pnl"]) - D(tr["fees"]) - D(tr["slippage"])
    assert D(tr["net_pnl"]) == s.account.realized_pnl
    assert s.account.cash == D(10000) + s.account.realized_pnl and not s.account.positions


def test_spot_sell_closes_the_long_and_never_opens_a_short():
    s = sim()
    run(s, [flat(0), flat(1), flat(2)], {T0 + H: signal(0), T0 + 3 * H: signal(2, side="SELL", stop=102, tp=96)})
    assert kinds(s, "signal")[-1].data["action"] == "close_opposite"
    s.on_candle(flat(3), None)
    assert not s.account.positions and s.closed_trades[0]["exit_reasons"] == ["opposite_signal"]
    s.on_candle(flat(4), signal(4, side="SELL", stop=102, tp=96))
    assert kinds(s, "signal")[-1].data["reason"] == "spot_no_short" and not s.pending
    assert all(p.side == "BUY" for p in s.account.positions.values())


def test_spot_and_futures_accounts_are_separate():
    with pytest.raises(Exception):
        SpotAccount(BacktestConfig(mode="futures"))
    with pytest.raises(Exception):
        FuturesAccount(BacktestConfig(mode="spot"))
    with pytest.raises(RiskInputError):
        BacktestConfig(mode="margin")
    assert BacktestConfig().mode == "spot"                              # default


def test_futures_short_profit_margin_and_funding():
    s = sim(mode="futures")
    run(s, [flat(0)], {T0 + H: signal(0, side="SELL", stop=102.0, tp=96.0)})
    s.on_candle(flat(1, price=100), None)
    pos = next(iter(s.account.positions.values()))
    assert pos.margin == pos.quantity * pos.entry_price / D(2)          # leverage 2, isolated
    assert pos.liquidation_price == pos.entry_price * (1 + D("0.5")) / (1 + D("0.005"))
    # funding at 08:00 UTC (candle 8 opens at 08:00): adverse mode -> the short pays too
    for i in range(2, 9):
        s.on_candle(flat(i, price=99.5), None)
    assert kinds(s, "funding") and pos.funding > 0
    s.on_candle(candle(9, 99.5, 99.6, 95.0, 95.5), None)               # target 96 traded through
    tr = s.closed_trades[0]
    assert tr["side"] == "SELL" and D(tr["net_pnl"]) > 0 and D(tr["funding"]) > 0
    assert s.account.wallet == D(10000) + s.account.realized_pnl
    _equity_identity(s)


def test_futures_liquidation_on_a_gap_loses_the_margin():
    s = sim(mode="futures", leverage="5")
    run(s, [flat(0)], {T0 + H: signal(0, stop=96.0, tp=108.0, atr=2.0)})
    s.on_candle(flat(1), None)
    pos = next(iter(s.account.positions.values()))
    margin = pos.margin
    s.on_candle(candle(2, 70, 71, 69, 70), None)                       # gap far beyond the liquidation price
    ev = kinds(s, "liquidation")[0]
    assert ev.data["at_open"] if "at_open" in ev.data else True
    tr = s.closed_trades[0]
    assert D(tr["price_pnl"]) == -margin and tr["exit_reasons"] == ["liquidation"]


def test_futures_rejects_stop_beyond_liquidation():
    s = sim(mode="futures", leverage="20")
    run(s, [flat(0)], {T0 + H: signal(0, stop=94.0, tp=112.0, atr=3.0)})
    s.on_candle(flat(1), None)
    assert kinds(s, "order_rejected")[0].data["code"] == "stop_beyond_liquidation"


def test_multiple_positions_and_risk_sees_all_of_them():
    s = sim(max_positions_per_symbol=4)
    sigs = {T0 + (i + 1) * H: signal(i, sid=f"s{i}") for i in (0, 2, 4, 6)}
    run(s, [flat(i) for i in range(8)], sigs)
    assert len(s.account.positions) == 3                               # RiskConfig.max_open_positions = 3
    rd = [e for e in kinds(s, "risk_decision")]
    assert rd[-1].data["approved"] is False
    assert "max_positions_reached" in rd[-1].data["reasons"]
    qty = [D(e.data["quantity"]) for e in rd[:3]]
    assert qty[2] < qty[0]                                             # the 3rd is cut by the exposure cap
    view = s.account.risk_view(s.marks(), s.now)
    assert len(view.positions) == 3 and view.open_risk(Costs()) <= D(10000) * D("0.03")


def test_duplicate_position_and_duplicate_order_are_prevented():
    s = sim()
    run(s, [flat(0), flat(1), flat(2)], {T0 + H: signal(0), T0 + 3 * H: signal(2)})
    assert kinds(s, "signal")[-1].data["reason"] == "duplicate_position"
    s2 = sim(max_positions_per_symbol=3)
    same = signal(0, sid="same-id")
    s2.on_candle(flat(0), same)
    s2.on_candle(flat(1), None)
    twin = signal(1, sid="same-id")
    s2.on_candle(flat(2), None)
    s2.on_candle(candle(3, 100, 100.1, 99.9, 100), signal(3, sid="same-id"))
    assert kinds(s2, "signal")[-1].data["reason"] == "duplicate_order" and twin


def test_signals_never_bypass_risk_validation():
    s = sim(enabled=False)                                             # kill switch DISABLED (Phase 8 default)
    run(s, [flat(0), flat(1), flat(2)], {T0 + H: signal(0)})
    rd = kinds(s, "risk_decision")[0]
    assert not rd.data["approved"] and "kill_switch_disabled" in rd.data["reasons"]
    assert not kinds(s, "order_submitted") and not s.account.positions


def test_daily_loss_limit_halts_and_blocks_new_trades():
    s = sim(risk=RiskConfig(max_daily_loss_pct="0.015", risk_per_trade_pct="0.01", cooldown_after_loss_ms=0,
                            max_consecutive_losses=10), max_positions_per_symbol=3)
    run(s, [flat(0), flat(1)], {T0 + H: signal(0, sid="a")})
    s.on_candle(candle(2, 100, 100.1, 97.0, 97.5), signal(2, entry=97.5, stop=95.5, tp=101.5, sid="b"))
    # the 2nd trade is sized to the remaining daily room (Phase 8), so only a gap through its stop can
    # push the day's loss past the limit
    s.on_candle(flat(3, price=97.5), None)                             # the 2nd entry fills here
    s.on_candle(candle(4, 94.0, 94.2, 93.5, 94.0), None)
    assert kinds(s, "stop_loss")[-1].data["gap"]
    assert s.risk.kill_switch.state == "HALTED"
    assert "daily_loss_limit_reached" in s.risk.kill_switch.halts
    s.on_candle(flat(5, price=94.0), signal(5, entry=94.0, stop=92.0, tp=98.0, sid="c"))
    assert not kinds(s, "risk_decision")[-1].data["approved"]
    assert kinds(s, "kill_switch")


def test_drawdown_and_equity_curve():
    s = sim()
    run(s, [flat(0), flat(1)], {T0 + H: signal(0)})
    s.on_candle(candle(2, 100, 100.1, 97.0, 97.5), None)
    eq = [c[1] for c in s.curve]
    dd = [c[4] for c in s.curve]
    assert eq[-1] < eq[0] and dd[-1] == (max(eq) - eq[-1]) / max(eq)


def test_time_exit_and_end_of_data_close():
    s = sim()
    s.max_holding_bars = 2
    run(s, [flat(0), flat(1), flat(2), flat(3)], {T0 + H: signal(0)})
    assert s.closed_trades[0]["exit_reasons"] == ["time_exit"]
    assert s.closed_trades[0]["exit_ts"] == T0 + 3 * H                 # next open after the 2nd held close
    s2 = sim()
    run(s2, [flat(0), flat(1), flat(2)], {T0 + H: signal(0)})
    s2.finish()
    assert s2.closed_trades[0]["exit_reasons"] == ["end_of_data"] and not s2.account.positions


def test_check_books_flags_broken_state():
    a = SpotAccount(BacktestConfig())
    a.cash = D(-1)
    assert check_books(a, {"SOL/USDT": D(100)})


# --------------------------------------------------- look-ahead and replay

def _causal_strategy(df):
    """A rule that only reads closes up to each decision candle."""
    closes = df["close"].to_numpy()
    sigs = {}
    for i in range(5, len(df)):
        if closes[i] > closes[i - 5] * 1.01:
            sig = baseline_signal(strategy="mom", config_id="m", side="BUY", symbol="SOL/USDT", timeframe="1h",
                                  open_ts=int(df.timestamp.iloc[i]), close=float(closes[i]),
                                  atr=float(closes[i]) * 0.01, stop_atr=2, target_rr=2, expiry_bars=3,
                                  schema_id="s", costs=Costs(), spec=InstrumentSpec())
            sigs[sig.signal_ts] = sig
    st = Strategy(sigs)
    st.name = "mom"
    return st


def _walk(n, seed):
    rng = np.random.default_rng(seed)
    return 100 * np.exp(np.cumsum(rng.normal(0, 0.008, n)))


def test_future_data_cannot_change_past_events():
    base = _walk(600, 3)
    other = base.copy()
    cut = 400
    other[cut:] = _walk(200, 99) * base[cut - 1] / 100                  # a different future
    a, b = frame(base), frame(other)
    ra = run_backtest(a, _causal_strategy(a), keep_routine_events=True)
    rb = run_backtest(b, _causal_strategy(b), keep_routine_events=True)
    cut_ts = T0 + cut * H
    ea = [e for e in ra.events if e["ts"] < cut_ts]
    eb = [e for e in rb.events if e["ts"] < cut_ts]
    assert len(ea) > 1000 and ea == eb
    assert [c for c in ra.curve if c[0] < cut_ts] == [c for c in rb.curve if c[0] < cut_ts]
    assert ra.fingerprint() != rb.fingerprint()                         # the futures really differ


def test_deterministic_replay():
    df = frame(_walk(500, 5))
    r1 = run_backtest(df, _causal_strategy(df), config=BacktestConfig(mode="futures"))
    r2 = run_backtest(df, _causal_strategy(df), config=BacktestConfig(mode="futures"))
    assert r1.trades and r1.fingerprint() == r2.fingerprint()


def test_hold_and_buy_and_hold_benchmarks():
    df = frame(np.linspace(100, 120, 200))
    hold = run_backtest(df, HoldStrategy())
    assert hold.final_equity == D(10000) and not hold.trades
    bh = run_backtest(df, BuyAndHold())
    tr = bh.trades[0]
    expected = D(10000) + D(tr["net_pnl"])
    assert bh.final_equity == expected and D(tr["fees"]) > 0
    gross_move = Decimal(120) / Decimal(100) - 1
    assert (bh.final_equity / D(10000) - 1) < gross_move                # costs make it worse than the price move


def test_state_roundtrip_continues_identically():
    df = frame(_walk(300, 11))
    st = _causal_strategy(df)
    from app.backtest.engine import candle_rows
    rows = candle_rows(df, "1h", None, None)
    full = sim()
    run(full, rows, st.signals)
    part = sim()
    run(part, rows[:150], st.signals)
    state = part.to_state()
    fresh = sim()
    fresh.load_state(state)
    run(fresh, rows[150:], st.signals)
    assert fresh.to_state()["account"] == full.to_state()["account"]
    assert fresh.closed_trades == full.closed_trades[len(part.closed_trades):]
