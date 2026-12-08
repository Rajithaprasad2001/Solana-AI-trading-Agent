"""Shared builders for risk-engine tests."""

from __future__ import annotations

from types import SimpleNamespace

from app.risk import KillSwitch, PortfolioState, Position, RiskConfig, RiskEngine
from app.signals.types import Signal
from app.smc.types import SMCObject, Transition

HOUR = 3_600_000
T0 = 1_767_225_600_000            # 2026-01-01T00:00:00Z
SYMBOL = "SOL/USDT"


def signal(direction="BUY", entry=100.0, stop=96.0, target=110.0, ts=T0, valid_bars=3, atr=2.0,
           symbol=SYMBOL, **kw) -> Signal:
    rr = abs(target - entry) / abs(entry - stop) if None not in (stop, target) and stop != entry else None
    fields = dict(signal_id=f"sig:test:{direction}:{ts}", symbol=symbol, timeframe="1h", direction=direction,
                  signal_ts=ts, candle_open_ts=ts - HOUR, valid_until_ts=ts + valid_bars * HOUR,
                  entry_reference=entry, stop_loss=stop, take_profit=target, risk_reward=rr, risk_reward_net=rr,
                  confidence={"level": "medium"}, evidence=[], invalidation=[], reasons=[], model=None,
                  feature_schema_id="sol_ta@test", smc_context={"atr": atr}, htf_confirmation={}, technical={},
                  volatility={}, setup={"key": f"{direction}:test"}, inputs={}, engine_version="signals@test",
                  config_id="test")
    fields.update(kw)
    return Signal(**fields)


def enabled_engine(config: RiskConfig | None = None, now=T0, **kw) -> RiskEngine:
    ks = KillSwitch()
    ks.enable(by="test", reason="unit test", now_ms=now - 1)
    return RiskEngine(config or RiskConfig(), kill_switch=ks, **kw)


def account(balance="10000", positions=(), marks=None, now=T0) -> PortfolioState:
    return PortfolioState(balance=balance, positions=tuple(positions), marks={SYMBOL: "100"} if marks is None else marks, as_of_ms=now)


def position(pid="p1", side="BUY", qty="10", entry="100", stop="95", symbol=SYMBOL, opened=T0 - 5 * HOUR):
    return Position(pid, symbol, side, qty, entry, stop, opened)


def evaluate(engine, sig, acct=None, price=None, now=None, market_ts=None, **kw):
    now = sig.signal_ts if now is None else now
    return engine.evaluate(sig, account=acct or account(now=now), now_ms=now,
                           market_price=sig.entry_reference if price is None else price,
                           market_ts=now if market_ts is None else market_ts, **kw)


def codes(decision) -> set:
    return {r["code"] for r in decision.reasons}


# ------------------------------------------------------------ fake SMC views

def obj(kind, price, det, conf, direction="neutral", lower=None, transitions=(), **meta) -> SMCObject:
    return SMCObject(id=f"SOLUSDT:1h:{kind}:{det}", type=kind, symbol=SYMBOL, timeframe="1h", direction=direction,
                     detection_ts=det, confirmation_ts=conf, upper=price, lower=price if lower is None else lower,
                     initial_status="active", label=kind, transitions=list(transitions), meta=dict(meta))


def view(swings=(), order_blocks=(), last_break=None, atr=2.0, last_close=100.0, as_of=T0):
    return SimpleNamespace(objects={"swings": list(swings), "order_blocks": list(order_blocks)},
                           last_break=last_break, atr=atr, last_close=last_close, as_of_ts=as_of)


def invalidated(ts):
    return [Transition(ts, "invalidated")]
