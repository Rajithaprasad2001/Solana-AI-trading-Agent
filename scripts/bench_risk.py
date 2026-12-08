"""Risk engine benchmark (single process, synthetic inputs; no market data needed).

    docker compose run --rm dev python scripts/bench_risk.py
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.risk import (Costs, InstrumentSpec, KillSwitch, PortfolioState, Position, RiskConfig,  # noqa: E402
                      RiskEngine, size_position)
from app.risk.analytics import risk_report  # noqa: E402
from app.signals.types import Signal  # noqa: E402

HOUR = 3_600_000
T0 = 1_767_225_600_000


def make_signal(i: int) -> Signal:
    ts = T0 + i * HOUR
    return Signal(signal_id=f"bench:{i}", symbol="SOL/USDT", timeframe="1h", direction="BUY", signal_ts=ts,
                  candle_open_ts=ts - HOUR, valid_until_ts=ts + 3 * HOUR, entry_reference=100.0, stop_loss=96.0,
                  take_profit=110.0, risk_reward=2.5, risk_reward_net=2.2, confidence={}, evidence=[], invalidation=[],
                  reasons=[], model=None, feature_schema_id="x", smc_context={"atr": 2.0}, htf_confirmation={},
                  technical={}, volatility={}, setup={"key": f"BUY:{i}"}, inputs={}, engine_version="bench",
                  config_id="bench")


def timeit(label: str, fn, n: int) -> None:
    fn(0)
    t = time.perf_counter()
    for i in range(1, n + 1):
        fn(i)
    dt = (time.perf_counter() - t) / n
    print(f"{label:<62} {dt * 1e6:9.1f} us   ({1 / dt:,.0f}/s)")


def main() -> None:
    cfg, spec, costs = RiskConfig(), InstrumentSpec(), Costs()
    timeit("size_position (Decimal, costs, rounding)", lambda i: size_position(
        side="BUY", equity="10000", entry="150.37", stop="146.12", risk_pct=cfg.risk_per_trade_pct, costs=costs,
        spec=spec), 20_000)

    ks = KillSwitch()
    ks.enable(by="bench", reason="benchmark", now_ms=T0 - 1)
    eng = RiskEngine(cfg, kill_switch=ks)
    flat = PortfolioState(balance="10000", marks={"SOL/USDT": "100"})
    timeit("evaluate: flat account, approved", lambda i: eng.evaluate(
        make_signal(i), account=flat, now_ms=T0 + i * HOUR, market_price=100.0, market_ts=T0 + i * HOUR), 5_000)

    pos = tuple(Position(f"p{k}", "SOL/USDT", "BUY", "2", "99", "97", T0) for k in range(2))
    busy = PortfolioState(balance="10000", positions=pos, marks={"SOL/USDT": "100"})
    eng2 = RiskEngine(cfg, kill_switch=ks)
    timeit("evaluate: 2 open positions, approved", lambda i: eng2.evaluate(
        make_signal(i), account=busy, now_ms=T0 + i * HOUR, market_price=100.0, market_ts=T0 + i * HOUR), 5_000)

    eng3 = RiskEngine(cfg)                                   # DISABLED: rejected, plan still computed
    timeit("evaluate: kill switch DISABLED (rejected)", lambda i: eng3.evaluate(
        make_signal(i), account=flat, now_ms=T0 + i * HOUR, market_price=100.0, market_ts=T0 + i * HOUR), 5_000)

    timeit("risk_report (dashboard JSON)", lambda i: risk_report(eng2, busy, T0 + 6000 * HOUR), 5_000)


if __name__ == "__main__":
    main()
