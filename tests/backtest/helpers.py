"""Synthetic candles and signals for backtest / paper-trading tests (no market data needed)."""

from __future__ import annotations

from decimal import Decimal

import numpy as np
import pandas as pd

from app.backtest.config import BacktestConfig
from app.backtest.engine import make_risk_engine
from app.backtest.events import EventLog
from app.backtest.execution import Candle
from app.backtest.simulation import Simulation
from app.risk.config import Costs, RiskConfig
from app.risk.money import D
from app.risk.targets import net_rr
from app.signals.types import Signal

H = 3_600_000
T0 = 1_767_225_600_000          # 2026-01-01T00:00Z


def candle(i: int, o, h, low, c, v=1_000_000) -> Candle:
    return Candle.from_row(T0 + i * H, T0 + (i + 1) * H, o, h, low, c, v)


def flat(i: int, price=100.0, v=1_000_000) -> Candle:
    return candle(i, price, price + 0.1, price - 0.1, price, v)


def signal(i: int, side: str = "BUY", entry: float = 100.0, stop: float | None = None, tp: float | None = None,
           atr: float = 1.0, sid: str | None = None, expiry_bars: int = 3, model: dict | None = None) -> Signal:
    """Signal decided at the CLOSE of candle i."""
    stop = stop if stop is not None else (entry - 2 * atr if side == "BUY" else entry + 2 * atr)
    tp = tp if tp is not None else (entry + 4 * atr if side == "BUY" else entry - 4 * atr)
    close_ts = T0 + (i + 1) * H
    rr = abs(tp - entry) / abs(entry - stop)
    rr_net = float(round(net_rr(side, D(entry), D(stop), D(tp), Costs()), 6))
    return Signal(signal_id=sid or f"sig:test:{side}:{close_ts}", symbol="SOL/USDT", timeframe="1h", direction=side,
                  signal_ts=close_ts, candle_open_ts=close_ts - H, valid_until_ts=close_ts + expiry_bars * H,
                  entry_reference=entry, stop_loss=stop, take_profit=tp, risk_reward=rr, risk_reward_net=rr_net,
                  confidence={"level": "medium"}, evidence=[], invalidation=[], reasons=[], model=model,
                  feature_schema_id="schema-test", smc_context={"atr": atr}, htf_confirmation={}, technical={},
                  volatility={}, setup={"key": f"{side}:{close_ts}"}, inputs={}, engine_version="test@1",
                  config_id="cfg-test")


def sim(mode: str = "spot", risk: RiskConfig | None = None, enabled: bool = True, **cfg) -> Simulation:
    config = BacktestConfig(mode=mode, **cfg)
    engine, spec = make_risk_engine(config, risk or RiskConfig(), T0)
    if not enabled:
        engine.kill_switch.disable(by="test", reason="default state", now_ms=T0)
    return Simulation(config, engine, strategy="test", spec=spec, log=EventLog())


def run(s: Simulation, candles: list[Candle], signals: dict | None = None) -> Simulation:
    signals = signals or {}
    for c in candles:
        s.on_candle(c, signals.get(c.close_ts))
    return s


def kinds(s: Simulation, *names) -> list:
    return [e for e in s.log.events if e.kind in names]


def frame(closes, *, start: int = 0, spread: float = 0.002, volume: float = 1e6) -> pd.DataFrame:
    """OHLCV frame where each open equals the previous close."""
    closes = np.asarray(closes, dtype="float64")
    opens = np.r_[closes[0], closes[:-1]]
    return pd.DataFrame({"timestamp": T0 + (start + np.arange(len(closes))) * H, "open": opens,
                         "high": np.maximum(opens, closes) * (1 + spread),
                         "low": np.minimum(opens, closes) * (1 - spread), "close": closes,
                         "volume": np.full(len(closes), volume)})


def dec(x) -> Decimal:
    return D(x)
