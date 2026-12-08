"""RiskEngine: approval, reason codes, portfolio limits, account limits, kill switch, fail-closed behaviour."""

from dataclasses import replace
from decimal import Decimal

import pytest

from app.risk import ENABLED, HALTED, InstrumentSpec, KillSwitch, RiskConfig, RiskEngine
from app.risk.money import D
from app.signals.interfaces import ExecutionBlocked, PaperOrderIntent, RiskValidator
from app.signals.validation import SignalValidator
from tests.risk.helpers import HOUR, SYMBOL, T0, account, codes, enabled_engine, evaluate, position, signal

DAY = 24 * HOUR


def test_approved_buy_with_full_plan():
    eng, sig = enabled_engine(), signal()
    d = evaluate(eng, sig)
    assert d.approved, d.reasons
    assert isinstance(eng, RiskValidator)
    assert d.signal_id == sig.signal_id and d.signal_hash == sig.content_hash and d.validator == eng.name
    z = d.plan["size"]
    assert D(z["max_expected_loss"]) <= Decimal("100") and d.quantity == float(z["quantity"]) > 0
    assert d.stop_loss == 96.0 and d.take_profit == 110.0
    assert D(d.plan["risk_reward"]["net"]) >= D("1.5")
    assert all(c["passed"] for c in d.checks.values())


def test_approved_sell():
    d = evaluate(enabled_engine(), signal("SELL", entry=100.0, stop=104.0, target=90.0))
    assert d.approved and d.stop_loss == 104.0 and d.take_profit == 90.0


def test_kill_switch_is_disabled_by_default():
    d = evaluate(RiskEngine(), signal())
    assert not d.approved and "kill_switch_disabled" in codes(d)
    assert d.quantity is None and d.reasons[0]["code"] == "kill_switch_disabled"
    assert "size" in d.plan                       # the plan is still shown for transparency


def test_rejections_have_explicit_codes():
    """A fresh engine per case: one engine refuses time going backwards (tested separately)."""
    assert codes(evaluate(enabled_engine(), signal(direction="HOLD"))) == {"not_actionable"}
    assert "unsupported_symbol" in codes(evaluate(enabled_engine(), signal(symbol="BTC/USDT")))
    assert "signal_expired" in codes(evaluate(enabled_engine(), signal(), now=T0 + 3 * HOUR + 1))
    assert "signal_from_future" in codes(evaluate(enabled_engine(), signal(), now=T0 - 1, market_ts=T0 - 1))
    assert "entry_price_deviation" in codes(evaluate(enabled_engine(), signal(), price=101.5))
    assert "missing_stop_loss" in codes(evaluate(enabled_engine(), signal(stop=None)))
    assert "invalid_stop_loss" in codes(evaluate(enabled_engine(), signal(stop=101.0)))
    assert "stop_too_wide" in codes(evaluate(enabled_engine(), signal(stop=90.0, atr=1.0)))
    assert "invalid_take_profit" in codes(evaluate(enabled_engine(), signal(target=99.0)))
    assert "risk_reward_below_minimum" in codes(evaluate(enabled_engine(), signal(target=104.0)))
    assert "invalid_signal" in codes(evaluate(enabled_engine(), replace(signal(), executable=True)))
    no_short = enabled_engine(specs={SYMBOL: InstrumentSpec(allow_short=False)})
    assert "short_not_allowed" in codes(evaluate(no_short, signal("SELL", stop=104.0, target=90.0)))


def test_stop_is_rejected_not_widened():
    d = evaluate(enabled_engine(), signal(stop=99.95))           # 0.05% stop: too tight
    assert not d.approved and "stop_too_tight" in codes(d) and d.stop_loss is None


def test_stop_already_breached_at_market_price():
    d = evaluate(enabled_engine(), signal(), price=95.9)
    assert {"stop_already_breached", "entry_price_deviation"} <= codes(d)
    d2 = evaluate(enabled_engine(RiskConfig(max_entry_deviation_pct="0.1")), signal(), price=95.9)
    assert "stop_already_breached" in codes(d2)


# --------------------------------------------------------------- market data

def test_invalid_market_data_halts_trading():
    for price, ts in ((float("nan"), T0), (0.0, T0), (-1.0, T0), (100.0, T0 + 1), (100.0, T0 - 2 * HOUR)):
        eng = enabled_engine()
        d = eng.evaluate(signal(), account=account(), now_ms=T0, market_price=price, market_ts=ts)
        assert not d.approved and "invalid_market_data" in codes(d), (price, ts)
        assert eng.kill_switch.state == HALTED and "invalid_market_data" in eng.kill_switch.halts


def test_missing_market_timestamp_rejects_without_halting():
    eng = enabled_engine()
    d = eng.evaluate(signal(), account=account(), now_ms=T0, market_price=100.0)
    assert not d.approved and codes(d) == {"market_data_timestamp_missing"} and eng.kill_switch.state == ENABLED


# --------------------------------------------------------------- account

@pytest.mark.parametrize("balance", ["0", "-50"])
def test_invalid_account_balance_halts(balance):
    eng = enabled_engine()
    d = evaluate(eng, signal(), acct=account(balance=balance))
    assert not d.approved and "invalid_account_balance" in codes(d) and eng.kill_switch.state == HALTED


@pytest.mark.parametrize("acct", [
    lambda: account(positions=[position("a"), position("a")]),                       # duplicate ids
    lambda: account(positions=[position(symbol="ETH/USDT")], marks={SYMBOL: "100", "ETH/USDT": "100"}),
    lambda: account(positions=[position()], marks={}),                               # no mark
    lambda: account(positions=[position(stop="101")]),                               # price beyond its stop
    lambda: account(balance="500", positions=[position(qty="10")]),                  # cost > balance
])
def test_inconsistent_portfolio_halts(acct):
    eng = enabled_engine()
    d = evaluate(eng, signal(), acct=acct())
    assert not d.approved and "portfolio_inconsistent" in codes(d)
    assert eng.kill_switch.state == HALTED


def test_non_portfolio_account_is_rejected():
    eng = enabled_engine()
    d = eng.evaluate(signal(), account={"equity": 10000}, now_ms=T0, market_price=100.0, market_ts=T0)
    assert "portfolio_inconsistent" in codes(d) and eng.kill_switch.state == HALTED


def test_unexpected_error_fails_closed(monkeypatch):
    eng = enabled_engine()
    monkeypatch.setattr("app.risk.engine.size_position", lambda **kw: 1 / 0)
    d = evaluate(eng, signal())
    assert not d.approved and "risk_calculation_failed" in codes(d)
    assert eng.kill_switch.state == HALTED and "risk_calculation_failed" in eng.kill_switch.halts


# --------------------------------------------------------------- portfolio

def test_max_open_positions():
    pos = [position(f"p{i}", qty="1", stop="99") for i in range(3)]
    d = evaluate(enabled_engine(), signal(), acct=account(positions=pos))
    assert "max_positions_reached" in codes(d)


def test_conflicting_position_in_same_symbol():
    d = evaluate(enabled_engine(), signal("SELL", stop=104.0, target=90.0),
                 acct=account(positions=[position(qty="1", stop="95")]))
    assert "conflicting_position" in codes(d)


def test_existing_open_risk_reduces_the_new_size():
    eng = enabled_engine()
    flat = evaluate(eng, signal())
    # existing long: 25 SOL, entry 100, stop 92 -> about 2.2% of equity at risk; room left about 0.8%
    busy = evaluate(eng, signal(), acct=account(positions=[position(qty="25", stop="92")]))
    assert busy.approved and busy.quantity < flat.quantity
    assert busy.plan["size"]["budget_binding"] == "open_risk"
    total = D(busy.plan["budget"]["open_risk"]) + D(busy.plan["size"]["max_expected_loss"])
    assert total <= Decimal("300")                                 # 3% of 10,000


def test_open_risk_limit_reached():
    d = evaluate(enabled_engine(), signal(), acct=account(positions=[position(qty="37", stop="92")]))
    assert "max_open_risk_reached" in codes(d)


def test_exposure_and_balance_caps():
    # wide-enough stop for 1% but the symbol exposure limit is 30% of equity
    eng = enabled_engine(RiskConfig(max_symbol_exposure_pct="0.3"))
    d = evaluate(eng, signal(stop=99.0, target=104.0))
    assert d.approved and d.plan["size"]["limited_by"] == "max_notional"
    assert D(d.plan["size"]["notional"]) * D("1.001") <= Decimal("3000")
    full = evaluate(eng, signal(), acct=account(positions=[position(qty="30", stop="99")]))
    assert "symbol_exposure_limit" in codes(full)
    poor = evaluate(enabled_engine(), signal(), acct=account(balance="1000", positions=[position(qty="10", stop="99")]))
    assert "insufficient_balance" in codes(poor) or "gross_exposure_limit" in codes(poor)


def test_multiple_open_positions_are_all_counted():
    pos = [position("a", qty="5", stop="97"), position("b", "BUY", qty="3", entry="102", stop="99")]
    acct = account(balance="20000", positions=pos, marks={SYMBOL: "101"})
    d = evaluate(enabled_engine(), signal(entry=101.0, stop=97.0, target=112.0), acct=acct)
    assert d.approved
    assert D(d.plan["budget"]["open_risk"]) == acct.open_risk(enabled_engine().costs)
    assert acct.equity == Decimal("20000") + 5 * 1 + 3 * (-1)


# ---------------------------------------------------------- account limits

def test_daily_loss_limit_halts_until_next_utc_day():
    eng = enabled_engine()
    start = T0 + 1 * HOUR
    eng.on_equity(account("10000", now=start), start)                   # day start equity 10,000
    later = T0 + 5 * HOUR
    breaches = eng.on_equity(account("9690"), later)                    # -3.1%
    assert any(b["code"] == "daily_loss_limit_reached" for b in breaches)
    assert eng.kill_switch.state == HALTED
    d = evaluate(eng, signal(ts=later), acct=account("9690"))
    assert {"kill_switch_halted", "daily_loss_limit_reached"} <= codes(d)
    # next UTC day: released automatically, new day start equity
    nxt = T0 + DAY + HOUR
    assert eng.kill_switch.allows_trading(nxt)
    assert evaluate(eng, signal(ts=nxt), acct=account("9690")).approved


def test_daily_loss_room_limits_size():
    eng = enabled_engine()
    eng.on_equity(account("10000"), T0 + HOUR)                          # day start (UTC day of T0)
    d = evaluate(eng, signal(ts=T0 + 2 * HOUR), acct=account("9750"))                    # 2.5% down: 0.5% room left
    assert d.approved and d.plan["size"]["budget_binding"] == "daily_loss"
    assert D(d.plan["size"]["max_expected_loss"]) <= Decimal("9750") - Decimal("9700")


def test_drawdown_limit_needs_manual_resume():
    eng = enabled_engine()
    eng.on_equity(account("12000"), T0 - 3 * DAY)                       # peak
    eng.on_equity(account("10790"), T0 - 2 * DAY)                       # -10.08% from peak
    assert eng.kill_switch.state == HALTED and "max_drawdown_reached" in eng.kill_switch.halts
    assert not eng.kill_switch.allows_trading(T0 + 30 * DAY)            # no automatic release
    d = evaluate(eng, signal(), acct=account("10790"))
    assert "max_drawdown_reached" in codes(d)
    eng.kill_switch.resume(by="operator", reason="reviewed", now_ms=T0)
    assert "max_drawdown_reached" in codes(evaluate(eng, signal(), acct=account("10790")))   # still in breach
    assert eng.kill_switch.state == HALTED


def test_consecutive_losses_and_cooldowns():
    eng = enabled_engine()
    eng.on_trade_closed("-50", T0 - 10 * HOUR)
    d = evaluate(eng, signal(ts=T0 - 9 * HOUR - HOUR // 2), acct=account(now=T0))
    assert "cooldown_after_loss" in codes(d)                            # 1h after a loss
    eng.on_trade_closed("-40", T0 - 6 * HOUR)
    eng.on_trade_closed("-30", T0 - 3 * HOUR)                           # third loss in a row
    d = evaluate(eng, signal())
    assert "consecutive_loss_limit" in codes(d) and eng.monitor.state.consecutive_losses == 3
    assert eng.kill_switch.state == ENABLED                             # a cooldown, not a halt
    later = T0 + 21 * HOUR + 1                                          # 24h after the third loss
    assert evaluate(eng, signal(ts=later), acct=account(now=later)).approved
    eng.on_trade_closed("25", later)
    assert eng.monitor.state.consecutive_losses == 0


def test_manual_kill_switch_blocks_everything():
    eng = enabled_engine()
    eng.kill_switch.kill(by="operator", reason="exchange incident", now_ms=T0)
    d = evaluate(eng, signal())
    assert not d.approved and "kill_switch_halted" in codes(d)


# ------------------------------------------------------------- integration

def test_paper_intent_only_from_an_approval_and_uses_risk_levels():
    eng = enabled_engine(RiskConfig(take_profit_mode="rr", rr_target="2"))
    sig = signal(stop=96.004, target=110.0)
    d = evaluate(eng, sig)
    assert d.approved
    assert d.stop_loss == 96.0                                          # rounded away from entry to the tick
    v = SignalValidator(replace(SignalValidator().config, min_rr=1.0))
    intent = PaperOrderIntent.from_approval(sig, d, now_ms=T0, market_price=100.0, validator=v)
    assert intent.mode == "paper" and intent.quantity == d.quantity
    assert intent.stop_loss == d.stop_loss and intent.take_profit == d.take_profit != sig.take_profit
    rejected = evaluate(RiskEngine(), sig)
    with pytest.raises(ExecutionBlocked):
        PaperOrderIntent.from_approval(sig, rejected, now_ms=T0, market_price=100.0, validator=v)
    with pytest.raises(ExecutionBlocked):                               # approval bound to the exact signal
        PaperOrderIntent.from_approval(replace(sig, take_profit=111.0), d, now_ms=T0, market_price=100.0, validator=v)


def test_partial_take_profit_plan():
    eng = enabled_engine(RiskConfig(partial_take_profits=(("1.5", "0.5"), ("3", "0.5"))))
    d = evaluate(eng, signal())
    assert d.approved and len(d.plan["take_profit_levels"]) == 2
    qty = sum(D(x["quantity"]) for x in d.plan["take_profit_levels"])
    assert qty == D(d.plan["size"]["quantity"])
    assert D(d.plan["target"]["blended_net_rr"]) >= D("1.5")


def test_real_signal_from_the_signal_engine():
    from tests.signals.helpers import engine, inputs
    sig = engine().evaluate(inputs()).signal
    assert sig.direction == "BUY"
    eng = enabled_engine(now=sig.signal_ts)
    d = eng.evaluate(sig, account=account(now=sig.signal_ts, marks={SYMBOL: str(sig.entry_reference)}),
                     now_ms=sig.signal_ts, market_price=sig.entry_reference, market_ts=sig.signal_ts)
    assert d.signal_hash == sig.content_hash
    assert d.approved or codes(d) <= {"stop_too_tight", "stop_too_wide", "risk_reward_below_minimum"}, d.reasons


def test_clock_going_backwards_is_inconsistent():
    eng = enabled_engine()
    assert evaluate(eng, signal()).approved
    d = evaluate(eng, signal(ts=T0 - HOUR))
    assert "portfolio_inconsistent" in codes(d) and eng.kill_switch.state == HALTED


def test_decisions_are_deterministic():
    a = evaluate(enabled_engine(), signal())
    b = evaluate(enabled_engine(), signal())
    assert a == b


def test_kill_switch_shared_by_engines():
    ks = KillSwitch()
    e1, e2 = RiskEngine(kill_switch=ks), RiskEngine(kill_switch=ks)
    ks.enable(by="op", reason="paper session", now_ms=T0 - 1)
    assert evaluate(e1, signal()).approved
    ks.kill(by="op", reason="stop", now_ms=T0)
    assert not evaluate(e2, signal()).approved
