"""Signal decisions on hand-built scenarios: every gate, every required field, unavailable data."""

import math
from dataclasses import replace

import pytest

from app.signals import BUY, HOLD, SELL, SignalConfig
from app.signals.types import DISCLAIMER
from app.signals.validation import SignalValidator
from tests.signals.helpers import (
    BEAR_FEATURES,
    BULL_FEATURES,
    DECISION_ROW,
    SCHEMA_ID,
    SHORT_SETUP,
    codes,
    engine,
    inputs,
    ml,
)
from tests.smc.helpers import close_ts, ts

HOUR = 3_600_000


# ------------------------------------------------------------------ bullish / bearish

def test_bullish_scenario_gives_a_complete_buy_signal():
    d = engine().evaluate(inputs())
    s = d.signal
    assert d.status == "evaluated" and s.direction == BUY and d.passed == {BUY: s.setup["anchor_break_id"]}
    # required fields
    assert s.symbol == "SOL/USDT" and s.timeframe == "1h"
    assert s.signal_ts == close_ts(DECISION_ROW) and s.candle_open_ts == ts(DECISION_ROW)
    assert s.valid_until_ts == s.signal_ts + 3 * HOUR
    assert s.entry_reference == 105.2
    assert s.stop_loss == pytest.approx(102.5 - 0.25 * s.smc_context["atr"])       # protective HL 102.5 - buffer
    assert s.take_profit == 112.0                                                   # untouched BSL above
    assert s.risk_reward == pytest.approx((112.0 - 105.2) / (105.2 - s.stop_loss), abs=1e-4)
    assert 1.5 <= s.risk_reward_net < s.risk_reward                                 # costs reduce R:R
    assert s.confidence["level"] == "medium" and s.confidence["calibrated"] is False
    assert s.model["model_id"] == "test-model-v1" and s.model["research_only"] is True
    assert s.model["used_in_decision"] is True and s.model["mode"] == "veto"
    assert s.feature_schema_id == SCHEMA_ID
    assert s.smc_context["trend"] == "bullish" and s.smc_context["last_break"]["type"] == "bos"
    assert s.htf_confirmation["agree"] == 2 and s.htf_confirmation["passed"] is True
    sources = {e["source"] for e in s.evidence}
    assert {"smc", "htf", "ml", "technical", "volatility", "risk"} <= sources
    assert {"break", "structure"} <= {e["name"] for e in s.evidence if e["source"] == "smc"}
    kinds = {i["type"] for i in s.invalidation}
    assert {"stop_loss", "structure", "expiry", "entry_drift", "target_taken", "htf_trend"} <= kinds
    assert s.executable is False and s.disclaimer == DISCLAIMER
    assert not hasattr(s, "quantity")
    assert SignalValidator().check(s, now_ms=s.signal_ts, current_price=105.2).valid


def test_bearish_scenario_gives_a_mirrored_sell_signal():
    s = engine().evaluate(inputs(SHORT_SETUP, features=BEAR_FEATURES, htf=("bearish", "bearish"),
                                 prediction=ml(p_sell=0.30, p_buy=0.30))).signal
    assert s.direction == SELL
    assert s.entry_reference == pytest.approx(94.8)
    assert s.take_profit == pytest.approx(88.0) and s.stop_loss > s.entry_reference
    assert s.stop_loss == pytest.approx(97.5 + 0.25 * s.smc_context["atr"])
    assert s.smc_context["trend"] == "bearish"
    assert SignalValidator().check(s, now_ms=s.signal_ts).valid


def test_signal_id_and_hash_are_deterministic():
    a, b = engine().evaluate(inputs()).signal, engine().evaluate(inputs()).signal
    assert a.signal_id == b.signal_id and a.content_hash == b.content_hash
    assert a.signal_id.startswith(f"sig:SOLUSDT:1h:BUY:{close_ts(DECISION_ROW)}:")


# -------------------------------------------------------------- ML vs SMC

def test_ml_conflict_blocks_the_smc_setup():
    d = engine().evaluate(inputs(prediction=ml(p_sell=0.45, p_hold=0.30, p_buy=0.25)))
    assert d.signal.direction == HOLD and "ml_smc_conflict" in codes(d)
    assert d.passed == {}
    buy = next(r for r in d.signal.rejected if r["direction"] == BUY)
    assert [g["name"] for g in buy["failed"]] == ["ml"]                # everything else passed


def test_ml_and_smc_scores_are_kept_separate():
    s = engine().evaluate(inputs(prediction=ml(p_sell=0.2, p_hold=0.3, p_buy=0.5))).signal
    comps = s.confidence["components"]
    assert "smc_confluence" in comps and "ml_lean" not in comps           # veto mode: ML only blocks
    assert s.model["probabilities"] == {"SELL": 0.2, "HOLD": 0.3, "BUY": 0.5}
    s2 = engine(ml_mode="confirm").evaluate(inputs(prediction=ml(p_sell=0.2, p_hold=0.3, p_buy=0.5))).signal
    c2 = s2.confidence["components"]
    assert c2["ml_lean"]["value"] == pytest.approx(0.5 / 0.7, abs=1e-4)
    assert c2["smc_confluence"]["value"] == comps["smc_confluence"]["value"]   # SMC score unaffected by ML


def test_confirm_mode_needs_a_directional_lean():
    neutral = ml(p_sell=0.30, p_hold=0.40, p_buy=0.30)
    d = engine(ml_mode="confirm").evaluate(inputs(prediction=neutral))
    assert d.signal.direction == HOLD and "ml_confidence_insufficient" in codes(d)
    lean = ml(p_sell=0.25, p_hold=0.40, p_buy=0.35)                      # lean 0.583 >= 0.55
    assert engine(ml_mode="confirm").evaluate(inputs(prediction=lean)).signal.direction == BUY


def test_signal_mode_needs_the_model_itself_to_signal():
    weak = ml(p_sell=0.2, p_hold=0.4, p_buy=0.4)                         # BUY not the argmax over HOLD? tie -> SELL/HOLD order
    assert engine(ml_mode="signal").evaluate(inputs(prediction=weak)).signal.direction == HOLD
    strong = ml(p_sell=0.1, p_hold=0.3, p_buy=0.6)
    assert engine(ml_mode="signal").evaluate(inputs(prediction=strong)).signal.direction == BUY


def test_ml_off_ignores_the_model():
    d = engine(ml_mode="off").evaluate(inputs(prediction=None))
    assert d.signal.direction == BUY and d.signal.model is None


# ------------------------------------------------------------ insufficient evidence

def test_insufficient_smc_confluence_before_the_break():
    d = engine().evaluate(inputs(row=DECISION_ROW - 1))
    assert d.signal.direction == HOLD and "smc_confluence_insufficient" in codes(d)


def test_insufficient_confidence():
    d = engine(min_confidence="high").evaluate(inputs())
    assert d.signal.direction == HOLD and codes(d) >= {"confidence_below_minimum"}


def test_insufficient_technical_confirmation():
    d = engine().evaluate(inputs(features=BEAR_FEATURES))
    assert d.signal.direction == HOLD and "technical_confirmation_insufficient" in codes(d)


def test_htf_opposition_blocks():
    d = engine().evaluate(inputs(htf=("bullish", "bearish")))
    assert d.signal.direction == HOLD and "htf_not_confirmed" in codes(d)
    # allowing one opposing HTF passes the HTF gate, but HTF is then no longer a strong family
    loose = engine(htf_max_oppose=1).evaluate(inputs(htf=("bullish", "bearish")))
    assert loose.signal.direction == HOLD and codes(loose, BUY) == {"confidence_below_minimum"}
    assert engine(htf_max_oppose=1, min_confidence="low").evaluate(
        inputs(htf=("bullish", "bearish"))).signal.direction == BUY


def test_volatility_shock_blocks():
    d = engine().evaluate(inputs(features={**BULL_FEATURES, "volatility_24": 0.03, "volatility_168": 0.01}))
    assert d.signal.direction == HOLD and "volatility_unsuitable" in codes(d)
    d = engine().evaluate(inputs(features={**BULL_FEATURES, "atr_pct_14": 0.001}))
    assert "volatility_unsuitable" in codes(d)


# ------------------------------------------------------------- stop / risk-reward

def test_invalid_stop_loss_when_the_protective_swing_is_too_far():
    d = engine(max_stop_atr=1.0).evaluate(inputs())
    assert d.signal.direction == HOLD and "invalid_stop_loss" in codes(d)


def test_stop_is_widened_to_the_minimum_distance():
    s = engine(min_stop_atr=2.2).evaluate(inputs()).signal        # protective swing is ~1.96 ATR away
    assert s.direction == BUY
    assert s.entry_reference - s.stop_loss == pytest.approx(2.2 * s.smc_context["atr"])
    assert "widened" in s.setup["stop_rule"]


def test_invalid_risk_reward_and_target_too_close():
    d = engine(min_rr=2.5, rr_strong=3.0).evaluate(inputs())
    assert d.signal.direction == HOLD and "invalid_risk_reward" in codes(d)
    d = engine(min_reward_cost_multiple=30.0).evaluate(inputs())     # needs a 9% move, target is 6.5% away
    assert d.signal.direction == HOLD and "target_too_close" in codes(d)


def test_no_target_without_opposing_liquidity():
    inp = inputs()
    v = inp.base_view
    v.objects = {**v.objects, "liquidity_levels": [], "liquidity_pools": []}
    d = engine().evaluate(inp)
    assert d.signal.direction == HOLD and "no_target" in codes(d)


# ------------------------------------------------------------- unavailable data

@pytest.mark.parametrize("mutate, code", [
    (lambda i: setattr(i, "base_view", None), "missing_market_data"),
    (lambda i: setattr(i, "candle_open_ts", i.candle_open_ts - HOUR) or setattr(i, "as_of_ts", i.as_of_ts - HOUR),
     "missing_market_data"),
    (lambda i: setattr(i, "features", None), "features_unavailable"),
    (lambda i: i.features.update(rsi_14=math.nan), "features_unavailable"),
    (lambda i: setattr(i, "ml", None), "ml_unavailable"),
    (lambda i: setattr(i, "ml", ml(out_of_sample=False)), "ml_in_sample"),
    (lambda i: setattr(i, "ml", ml(p_sell=0.5, p_hold=0.5, p_buy=0.5)), "ml_invalid"),
    (lambda i: setattr(i, "ml", ml(feature_schema_id="other#1")), "ml_schema_mismatch"),
    (lambda i: i.htf_views.pop("1d"), "htf_data_missing"),
    (lambda i: setattr(i, "htf_views", {**i.htf_views, "4h": replace(i.htf_views["4h"],
                                                                     last_candle_ts=i.htf_views["4h"].last_candle_ts - 4 * HOUR)}),
     "htf_data_missing"),
    (lambda i: setattr(i, "base_view", replace(i.base_view, atr=None)), "atr_unavailable"),
    (lambda i: setattr(i, "base_view", replace(i.base_view, last_close=math.nan)), "invalid_market_data"),
])
def test_no_signal_when_required_data_is_missing_or_invalid(mutate, code):
    inp = inputs()
    mutate(inp)
    d = engine().evaluate(inp)
    assert d.status == "unavailable" and d.signal is None and d.passed == {}
    assert code in {i["code"] for i in d.issues}


def test_in_sample_ml_allowed_only_when_configured():
    assert engine(ml_allow_in_sample=True).evaluate(inputs(prediction=ml(out_of_sample=False))).signal.direction == BUY


# ------------------------------------------------------------------- config

def test_config_validation_and_id():
    assert SignalConfig().id == SignalConfig().id != SignalConfig(min_rr=2.0).id
    for bad in (dict(ml_mode="auto"), dict(min_confidence="max"), dict(higher_timeframes=("1h",)),
                dict(triggers=("magic",)), dict(min_stop_atr=5.0, max_stop_atr=4.0), dict(min_rr=0),
                dict(ml_min_lean=0.4), dict(expiry_bars=0), dict(fee_rate=0.5)):
        with pytest.raises(ValueError):
            SignalConfig(**bad)
