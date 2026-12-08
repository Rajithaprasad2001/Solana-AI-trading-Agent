"""Kill switch states and persistence; drawdown / daily-loss / streak monitoring; analytics; independence."""

import ast
import json
from decimal import Decimal
from pathlib import Path

import pytest

from app.config import Settings
from app.risk import DISABLED, ENABLED, HALTED, KillSwitch, LiveTradingForbidden, RiskConfig, RiskInputError, RiskMonitor
from app.risk.analytics import risk_report
from app.risk.killswitch import KillSwitchError
from app.risk.monitors import DAY_MS, next_utc_midnight
from tests.risk.helpers import HOUR, T0, account, enabled_engine, evaluate, position, signal

RISK_DIR = Path(__file__).resolve().parents[2] / "app" / "risk"


# ------------------------------------------------------------- kill switch

def test_default_is_disabled_and_enabling_needs_an_operator():
    ks = KillSwitch()
    assert ks.state == DISABLED and not ks.allows_trading(T0)
    assert ks.blocking_reason(T0)[0] == "kill_switch_disabled"
    with pytest.raises(KillSwitchError):
        ks.enable(by="", reason="x", now_ms=T0)
    ks.enable(by="op", reason="paper session", now_ms=T0)
    assert ks.state == ENABLED and ks.allows_trading(T0) and ks.events[-1]["event"] == "enable"


def test_no_live_mode():
    ks = KillSwitch()
    with pytest.raises(LiveTradingForbidden):
        ks.enable(by="op", reason="go live", now_ms=T0, mode="live")
    with pytest.raises(LiveTradingForbidden):
        KillSwitch.from_dict({"state": "ENABLED", "mode": "live"})
    with pytest.raises(RuntimeError):
        Settings(live_trading_enabled=True)


def test_halt_resume_and_disable_while_halted():
    ks = KillSwitch()
    ks.enable(by="op", reason="r", now_ms=T0)
    ks.kill(by="op", reason="incident", now_ms=T0 + 1)
    assert ks.state == HALTED and "manual_kill_switch" in ks.halts
    with pytest.raises(KillSwitchError):
        ks.enable(by="op", reason="again", now_ms=T0 + 2)          # must resume after review
    ks.disable(by="op", reason="off", now_ms=T0 + 3)
    assert ks.state == HALTED                                      # disabling does not clear a halt
    ks.resume(by="op", reason="reviewed", now_ms=T0 + 4)
    assert ks.state == ENABLED and not ks.halts
    ks.disable(by="op", reason="end of session", now_ms=T0 + 5)
    assert ks.state == DISABLED
    with pytest.raises(KillSwitchError):
        ks.resume(by="op", reason="x", now_ms=T0 + 6)


def test_daily_halt_releases_at_next_utc_midnight_only_if_alone():
    ks = KillSwitch()
    ks.enable(by="op", reason="r", now_ms=T0)
    release = next_utc_midnight(T0 + 5 * HOUR)
    ks.halt("daily_loss_limit_reached", "-3%", T0 + 5 * HOUR, release)
    assert not ks.allows_trading(release - 1) and ks.allows_trading(release)
    assert ks.events[-1]["event"] == "auto_release"
    ks.halt("daily_loss_limit_reached", "-3%", release + HOUR, release + DAY_MS)
    ks.halt("max_drawdown_reached", "-10%", release + 2 * HOUR, release + DAY_MS)   # never auto-released
    assert not ks.allows_trading(release + 2 * DAY_MS)
    assert ks.halts["max_drawdown_reached"]["release_at"] is None


def test_persistence_roundtrip(tmp_path):
    path = tmp_path / "risk" / "kill_switch.json"
    assert KillSwitch.load(path).state == DISABLED                  # missing file -> safe default
    ks = KillSwitch()
    ks.enable(by="op", reason="r", now_ms=T0)
    ks.halt("max_drawdown_reached", "dd", T0 + 1)
    ks.save(path)
    back = KillSwitch.load(path)
    assert back.state == HALTED and back.halts == ks.halts and back.events == ks.events
    assert json.loads(path.read_text())["mode"] == "paper"
    assert KillSwitch.from_dict({"state": "HALTED"}).halts            # a reasonless HALTED stays halted


# ---------------------------------------------------------------- monitors

def test_drawdown_and_daily_loss_measures():
    m = RiskMonitor(RiskConfig())
    m.observe_equity("10000", T0)
    m.observe_equity("11000", T0 + HOUR)
    m.observe_equity("10450", T0 + 2 * HOUR)
    assert m.drawdown("10450") == Decimal("0.05") and m.state.peak_equity == Decimal("11000")
    assert m.daily_loss("9900") == Decimal("0.01") and m.daily_pnl("10450") == Decimal("450")
    assert m.daily_floor() == Decimal("9700") and m.drawdown_floor() == Decimal("9900")
    m.observe_equity("10300", T0 + DAY_MS)                          # new UTC day
    assert m.state.day_start_equity == Decimal("10300") and m.daily_loss("10300") == 0
    assert m.state.max_drawdown_seen == Decimal(700) / Decimal(11000)      # 10300 vs peak 11000
    assert m.breaches("10100", T0 + DAY_MS) == []                  # dd 8.2%, day -1.9%
    assert {b["code"] for b in m.breaches("9900", T0 + DAY_MS)} == {"max_drawdown_reached",
                                                                    "daily_loss_limit_reached"}


def test_limit_is_reached_exactly_at_the_threshold():
    m = RiskMonitor(RiskConfig())
    m.observe_equity("10000", T0)
    assert [b["code"] for b in m.breaches("9700", T0)] == ["daily_loss_limit_reached"]
    assert m.breaches("9700.01", T0) == []


def test_streak_counting_and_cooldowns():
    cfg = RiskConfig(max_consecutive_losses=2, cooldown_after_loss_ms=0, loss_streak_cooldown_ms=10 * HOUR)
    m = RiskMonitor(cfg)
    m.record_trade("-1", T0)
    assert m.state.consecutive_losses == 1 and m.breaches("10000", T0 + 1) == []
    m.record_trade("0", T0 + 1)                                    # break-even: no change
    m.record_trade("-1", T0 + 2)
    b = m.breaches("10000", T0 + 3)
    assert [x["code"] for x in b] == ["consecutive_loss_limit"] and b[0]["release_at"] == T0 + 2 + 10 * HOUR
    m.record_trade("-1", T0 + 3 * HOUR)                           # another loss restarts the streak cooldown
    assert m.state.cooldown_until_ms == T0 + 13 * HOUR
    m.record_trade("5", T0 + 14 * HOUR)
    assert m.state.consecutive_losses == 0 and m.breaches("10000", T0 + 14 * HOUR) == []


def test_monitor_rejects_time_going_backwards_and_bad_equity():
    m = RiskMonitor(RiskConfig())
    m.observe_equity("10000", T0)
    with pytest.raises(RiskInputError) as e:
        m.observe_equity("10000", T0 - 1)
    assert e.value.code == "portfolio_inconsistent"
    with pytest.raises(RiskInputError):
        m.observe_equity("0", T0 + 1)


@pytest.mark.parametrize("kw", [dict(risk_per_trade_pct="0.06"), dict(risk_per_trade_pct="0.04"),
                                dict(max_gross_exposure_pct="2"), dict(stop_method="magic"),
                                dict(min_stop_pct="0.1", max_stop_pct="0.05"), dict(fee_rate="-0.001"),
                                dict(max_open_positions=0), dict(max_daily_loss_pct="1")])
def test_invalid_config_is_refused(kw):
    with pytest.raises(RiskInputError):
        RiskConfig(**kw)


def test_config_id_is_stable_and_float_inputs_are_exact():
    assert RiskConfig().id == RiskConfig().id
    assert RiskConfig(risk_per_trade_pct=0.01).risk_per_trade_pct == Decimal("0.01")
    assert RiskConfig(risk_per_trade_pct="0.005").id != RiskConfig().id


# --------------------------------------------------------------- analytics

def test_risk_report_fields_and_json():
    eng = enabled_engine()
    acct = account(balance="20000", positions=[position(qty="10", stop="95")], marks={"SOL/USDT": "98"})
    eng.on_equity(account("20000"), T0 - HOUR)
    eng.on_trade_closed("-20", T0 - HOUR)
    evaluate(eng, signal(), acct=acct, price=98.5)
    r = risk_report(eng, acct, T0)
    json.dumps(r)
    for key in ("account_equity", "available_balance", "current_exposure", "open_risk", "risk_per_trade",
                "daily_pnl", "max_drawdown", "current_drawdown", "consecutive_losses", "risk_status",
                "rejection_reasons"):
        assert key in r, key
    assert r["account_equity"] == 19980.0 and r["available_balance"] == 19000.0
    assert r["current_exposure"]["gross"] == 980.0 and r["consecutive_losses"] == 1
    assert r["exact"]["equity"] == "19980" and r["risk_status"]["kill_switch"] == ENABLED
    assert r["risk_status"]["mode"] == "paper"


def test_risk_report_on_an_inconsistent_portfolio():
    eng = enabled_engine()
    r = risk_report(eng, account(positions=[position()], marks={}), T0)
    assert r["risk_status"]["trading_allowed"] is False and "error" in r


# ------------------------------------------------------------ independence

def test_risk_engine_does_not_use_signal_rules_or_exchange_code():
    for path in RISK_DIR.glob("*.py"):
        tree = ast.parse(path.read_text())
        mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module} | \
               {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        forbidden = {"app.signals.rules", "app.signals.engine", "app.signals.config", "app.signals.history",
                     "app.signals.ml_source", "app.ml.models", "app.smc.engine", "ccxt", "app.data.exchange"}
        if path.name != "__main__.py":                         # the CLI wires data -> signals -> risk
            assert not (mods & forbidden), (path.name, mods & forbidden)
        else:
            assert not (mods & {"ccxt", "app.data.exchange"})
        src = path.read_text()
        for word in ("create_order", "withdraw", "apiKey", "api_key", "secret"):
            assert word not in src, (path.name, word)
