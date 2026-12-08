"""Expiry, duplicates, signal validation and the Phase 8 risk contract (signals are never orders)."""

from dataclasses import replace

import pytest

from app.signals import BUY, HOLD
from app.signals.interfaces import AccountState, ExecutionBlocked, PaperOrderIntent, RiskDecision, RiskValidator
from app.signals.validation import SignalValidator
from tests.signals.helpers import DECISION_ROW, codes, engine, inputs

HOUR = 3_600_000


@pytest.fixture(scope="module")
def buy():
    return engine().evaluate(inputs()).signal


def failures(result):
    return {c for c, _ in result.failures}


# ---------------------------------------------------------------- duplicates

def test_same_setup_inside_the_window_is_a_duplicate():
    eng, inp = engine(), inputs()
    first = eng.evaluate(inp)
    anchor = first.passed[BUY]
    earlier = [(inp.as_of_ts - 2 * HOUR, BUY, anchor)]
    d = eng.evaluate(inp, earlier)
    assert d.signal.direction == HOLD and "duplicate_signal" in codes(d)
    assert d.passed == {BUY: anchor}                    # still a pass: it keeps the setup blocked
    dup = next(r for r in d.signal.reasons if r["code"] == "duplicate_signal")
    assert dup["first_signal_ts"] == inp.as_of_ts - 2 * HOUR


def test_duplicate_window_and_setup_identity():
    eng, inp = engine(dedupe_window_bars=5), inputs()
    anchor = eng.evaluate(inp).passed[BUY]
    assert eng.evaluate(inp, [(inp.as_of_ts - 6 * HOUR, BUY, anchor)]).signal.direction == BUY   # outside window
    assert eng.evaluate(inp, [(inp.as_of_ts - 1 * HOUR, BUY, "another-break")]).signal.direction == BUY
    assert eng.evaluate(inp, [(inp.as_of_ts - 1 * HOUR, "SELL", anchor)]).signal.direction == BUY
    assert eng.evaluate(inp, [(inp.as_of_ts, BUY, anchor)]).signal.direction == BUY             # not earlier


def test_validator_rejects_an_already_accepted_setup(buy):
    r = SignalValidator().check(buy, now_ms=buy.signal_ts, accepted_setups={buy.setup["key"]})
    assert not r.valid and "duplicate_signal" in failures(r)


# ------------------------------------------------------------------- expiry

def test_expired_signal(buy):
    v = SignalValidator()
    assert v.check(buy, now_ms=buy.valid_until_ts).valid
    late = v.check(buy, now_ms=buy.valid_until_ts + 1)
    assert not late.valid and "expired" in failures(late)
    early = v.check(buy, now_ms=buy.signal_ts - 1)
    assert "future_signal" in failures(early)


def test_entry_drift_and_already_invalidated(buy):
    atr = buy.smc_context["atr"]
    v = SignalValidator()
    assert v.check(buy, now_ms=buy.signal_ts, current_price=buy.entry_reference + 0.9 * atr).valid
    assert "entry_drift" in failures(v.check(buy, now_ms=buy.signal_ts, current_price=buy.entry_reference + 1.1 * atr))
    far_stop = replace(buy, stop_loss=buy.entry_reference - 0.5 * atr,
                       risk_reward=(buy.take_profit - buy.entry_reference) / (0.5 * atr))
    r = v.check(far_stop, now_ms=buy.signal_ts, current_price=buy.entry_reference - 0.6 * atr)
    assert "invalidated" in failures(r)


# --------------------------------------------------------- invalid levels

def test_invalid_stop_loss_and_risk_reward_are_rejected(buy):
    v = SignalValidator()
    wrong_side = replace(buy, stop_loss=buy.entry_reference + 1.0)
    assert "invalid_stop_loss" in failures(v.check(wrong_side, now_ms=buy.signal_ts))
    no_stop = replace(buy, stop_loss=None)
    assert "invalid_levels" in failures(v.check(no_stop, now_ms=buy.signal_ts))
    bad_target = replace(buy, take_profit=buy.entry_reference - 1.0)
    assert "invalid_take_profit" in failures(v.check(bad_target, now_ms=buy.signal_ts))
    wrong_rr = replace(buy, risk_reward=buy.risk_reward + 1.0)
    assert "invalid_risk_reward" in failures(v.check(wrong_rr, now_ms=buy.signal_ts))
    low_net = replace(buy, risk_reward_net=1.0)
    assert "invalid_risk_reward" in failures(v.check(low_net, now_ms=buy.signal_ts))


def test_hold_and_tampered_signals_are_not_actionable(buy):
    v = SignalValidator()
    hold = engine().evaluate(inputs(row=DECISION_ROW - 1)).signal
    assert hold.direction == HOLD
    assert failures(v.check(hold, now_ms=hold.signal_ts)) == {"not_actionable"}
    edited = replace(buy, take_profit=buy.take_profit + 1)
    assert "tampered" in failures(v.check(edited, now_ms=buy.signal_ts, expected_hash=buy.content_hash))
    marked = replace(buy, executable=True)
    assert "executable_flag" in failures(v.check(marked, now_ms=buy.signal_ts))


# ---------------------------------------------------- Phase 8 risk contract

class FixedRiskValidator:
    """Test double standing in for the Phase 8 risk engine."""
    name = "test-risk@0"

    def __init__(self, approve=True, quantity=1.5):
        self.approve, self.quantity = approve, quantity

    def evaluate(self, signal, *, account, now_ms, market_price):
        return RiskDecision(signal_id=signal.signal_id, signal_hash=signal.content_hash, approved=self.approve,
                            validator=self.name, decided_at_ms=now_ms,
                            quantity=self.quantity if self.approve else None)


def test_no_order_intent_without_an_approved_risk_decision(buy):
    now, price = buy.signal_ts, buy.entry_reference
    assert isinstance(FixedRiskValidator(), RiskValidator)
    account = AccountState(equity=1000.0)
    rejected = FixedRiskValidator(approve=False).evaluate(buy, account=account, now_ms=now, market_price=price)
    with pytest.raises(ExecutionBlocked, match="no approved risk decision"):
        PaperOrderIntent.from_approval(buy, rejected, now_ms=now, market_price=price)
    with pytest.raises(ExecutionBlocked):
        PaperOrderIntent.from_approval(buy, None, now_ms=now, market_price=price)

    approved = FixedRiskValidator().evaluate(buy, account=account, now_ms=now, market_price=price)
    intent = PaperOrderIntent.from_approval(buy, approved, now_ms=now, market_price=price)
    assert intent.mode == "paper" and intent.side == BUY and intent.quantity == 1.5
    assert intent.signal_hash == buy.content_hash and intent.risk_validator == "test-risk@0"


def test_risk_decision_must_match_the_exact_signal_and_still_be_valid(buy):
    now, price = buy.signal_ts, buy.entry_reference
    approved = FixedRiskValidator().evaluate(buy, account=AccountState(1000.0), now_ms=now, market_price=price)
    edited = replace(buy, stop_loss=buy.stop_loss - 0.1)
    with pytest.raises(ExecutionBlocked, match="different"):
        PaperOrderIntent.from_approval(edited, approved, now_ms=now, market_price=price)
    with pytest.raises(ExecutionBlocked, match="validation"):
        PaperOrderIntent.from_approval(buy, approved, now_ms=buy.valid_until_ts + 1, market_price=price)
    with pytest.raises(ExecutionBlocked, match="future"):
        PaperOrderIntent.from_approval(buy, replace(approved, decided_at_ms=now + 1), now_ms=now, market_price=price)
    with pytest.raises(ExecutionBlocked, match="quantity"):
        PaperOrderIntent.from_approval(buy, replace(approved, quantity=0.0), now_ms=now, market_price=price)
    hold = engine().evaluate(inputs(row=DECISION_ROW - 1)).signal
    hold_ok = RiskDecision(hold.signal_id, hold.content_hash, True, "x", now, quantity=1.0)
    with pytest.raises(ExecutionBlocked):
        PaperOrderIntent.from_approval(hold, hold_ok, now_ms=hold.signal_ts, market_price=price)


def test_signal_package_has_no_exchange_or_order_code():
    import pathlib
    import re
    src = "\n".join(p.read_text() for p in pathlib.Path("app/signals").glob("*.py"))
    assert not re.search(r"\bccxt\b|create_order|create_market|withdraw|apiKey|api_key|secret", src)
