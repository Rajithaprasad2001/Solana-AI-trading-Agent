"""Backtest runner: replays closed candles through the event-driven ``Simulation``.

    for each candle (chronological):  Simulation.on_candle(candle, strategy.signal_at(candle close))

Each run starts flat with the configured balance and a fresh risk engine whose
kill switch is enabled in memory for the run ("backtest" operator). A drawdown
halt therefore stops new trades for the rest of the run: there is no operator
to resume it. Open positions are closed at the last close (exit costs paid).
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from decimal import Decimal

import pandas as pd

from app.backtest.accounts import Fill, SimPosition, SpotAccount
from app.backtest.config import BacktestConfig
from app.backtest.events import CANDLE, KINDS, MARKET_DATA, PORTFOLIO_UPDATE, EventLog
from app.backtest.execution import Candle, market_exit_price, slip
from app.backtest.simulation import Simulation
from app.data.timeframes import timeframe_to_ms
from app.risk.config import InstrumentSpec, RiskConfig
from app.risk.engine import RiskEngine
from app.risk.killswitch import KillSwitch
from app.risk.money import ZERO, floor_to, s
from app.risk.sizing import BUY, SELL

ROUTINE = {MARKET_DATA, CANDLE, PORTFOLIO_UPDATE}


@dataclass
class BacktestResult:
    strategy: str
    config: BacktestConfig
    risk_config_id: str | None
    start_ms: int
    end_ms: int
    curve: list                       # (close_ts, equity, balance, exposure, drawdown, open positions)
    trades: list
    stats: dict
    rejections: dict
    risk_rejections: dict
    first_rejection: dict
    events: list                      # non-routine events (dicts)
    event_counts: dict
    kill_switch: dict
    strategy_info: dict
    candles: int
    seconds: float
    initial_balance: Decimal
    totals: dict = field(default_factory=dict)

    @property
    def final_equity(self) -> Decimal:
        return self.curve[-1][1] if self.curve else self.initial_balance

    def fingerprint(self) -> str:
        """Hash of every trade and the whole equity curve: equal for equal inputs (deterministic replay)."""
        body = {"trades": [{k: v for k, v in t.items() if k != "meta"} for t in self.trades],
                "curve": [[c[0], s(c[1]), s(c[2]), s(c[3])] for c in self.curve]}
        return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def candle_rows(candles: pd.DataFrame, timeframe: str, start_ms: int | None, end_ms: int | None) -> list[Candle]:
    """Closed candles with open time >= start and close time <= end, as Decimal ``Candle`` objects."""
    step = timeframe_to_ms(timeframe)
    df = candles
    if start_ms is not None:
        df = df[df["timestamp"] >= start_ms]
    if end_ms is not None:
        df = df[df["timestamp"] + step <= end_ms]
    ts = df["timestamp"].to_numpy(dtype="int64")
    if len(ts) > 1 and not (ts[1:] > ts[:-1]).all():
        raise ValueError("candles must be strictly increasing in time")
    cols = [df[c].to_numpy(dtype="float64") for c in ("open", "high", "low", "close", "volume")]
    return [Candle.from_row(int(t), int(t) + step, *(float(c[i]) for c in cols)) for i, t in enumerate(ts)]


def make_risk_engine(config: BacktestConfig, risk_config: RiskConfig, start_ms: int, *, operator: str = "backtest"
                     ) -> tuple[RiskEngine, InstrumentSpec]:
    spec = InstrumentSpec(symbol=config.symbol, allow_short=config.is_futures)
    ks = KillSwitch()
    ks.enable(by=operator, reason=f"{config.mode} simulation (in memory, paper only)", now_ms=start_ms)
    return RiskEngine(risk_config, kill_switch=ks, specs={config.symbol: spec}), spec


def run_backtest(candles: pd.DataFrame, strategy, *, config: BacktestConfig | None = None,
                 risk_config: RiskConfig | None = None, start_ms: int | None = None, end_ms: int | None = None,
                 keep_routine_events: bool = False) -> BacktestResult:
    config = config or BacktestConfig()
    risk_config = risk_config or RiskConfig()
    rows = candle_rows(candles, config.timeframe, start_ms, end_ms)
    if not rows:
        raise ValueError("no candles in the requested period")
    t0 = time.perf_counter()
    if strategy.passive:
        return _buy_and_hold(rows, strategy, config, t0)
    risk, spec = make_risk_engine(config, risk_config, rows[0].open_ts)
    log = EventLog(keep=None if keep_routine_events else {k for k in KINDS if k not in ROUTINE})
    sim = Simulation(config, risk, strategy=strategy.name, spec=spec, log=log)
    sim.max_holding_bars = strategy.max_holding_bars
    for c in rows:
        sim.on_candle(c, strategy.signal_at(c.close_ts))
    sim.finish()
    return _result(sim, strategy, config, risk_config.id, rows, t0)


def _result(sim: Simulation, strategy, config, risk_id, rows, t0) -> BacktestResult:
    a = sim.account
    return BacktestResult(
        strategy=strategy.name, config=config, risk_config_id=risk_id, start_ms=rows[0].open_ts,
        end_ms=rows[-1].close_ts, curve=sim.curve, trades=sim.closed_trades, stats=dict(sim.stats),
        rejections=dict(sim.rejections), risk_rejections=dict(sim.risk_rejections),
        first_rejection=dict(sim.first_rejection), events=[e.to_dict() for e in sim.log.events],
        event_counts=dict(sim.log.counts),
        kill_switch=sim.risk.kill_switch.to_dict(), strategy_info=strategy.describe(), candles=len(rows),
        seconds=time.perf_counter() - t0, initial_balance=config.initial_balance,
        totals={"fees": a.fees_paid, "slippage": a.slippage_paid, "funding": a.funding_paid,
                "realized_pnl": a.realized_pnl})


def _buy_and_hold(rows: list[Candle], strategy, config: BacktestConfig, t0) -> BacktestResult:
    """Passive benchmark through the same spot accounting and cost model (no risk engine: it has no stop)."""
    spot_cfg = config if not config.is_futures else BacktestConfig(**{**config.to_dict(), "mode": "spot"})
    acct = SpotAccount(spot_cfg)
    spec = InstrumentSpec(symbol=config.symbol)
    first, last = rows[0], rows[-1]
    price = slip(BUY, first.open, spot_cfg.entry_slippage)
    qty = floor_to(acct.cash / (price * (1 + spot_cfg.fee_rate)), spec.step_size)
    pos = SimPosition(position_id="pos:buy_and_hold", symbol=config.symbol, side=BUY, quantity=qty,
                      initial_quantity=qty, entry_price=price, entry_market_price=first.open,
                      stop_loss=ZERO, targets=[], opened_at_ms=first.open_ts, planned_risk=ZERO,
                      meta={"strategy": strategy.name, "risk_managed": False})
    acct.open(pos, Fill(BUY, qty, first.open, price, qty * price * spot_cfg.fee_rate, first.open_ts))
    curve, peak = [], spot_cfg.initial_balance
    for c in rows:
        pos.bars_held += 1
        eq = acct.equity({config.symbol: c.close})
        peak = max(peak, eq)
        curve.append((c.close_ts, eq, acct.cash, qty * c.close, (peak - eq) / peak, 1))
    exit_price = market_exit_price(BUY, last.close, spot_cfg)
    acct.reduce(pos, Fill(SELL, qty, last.close, exit_price, qty * exit_price * spot_cfg.fee_rate, last.close_ts),
                "end_of_data")
    trade = acct.close_trade(pos, last.close_ts)
    eq = acct.cash
    peak = max(peak, eq)
    curve[-1] = (last.close_ts, eq, eq, ZERO, (peak - eq) / peak, 0)
    return BacktestResult(
        strategy=strategy.name, config=spot_cfg, risk_config_id=None, start_ms=first.open_ts, end_ms=last.close_ts,
        curve=curve, trades=[trade], stats={"entries": 1}, rejections={}, risk_rejections={}, first_rejection={},
        events=[],
        event_counts={}, kill_switch={}, strategy_info=strategy.describe(), candles=len(rows),
        seconds=time.perf_counter() - t0, initial_balance=spot_cfg.initial_balance,
        totals={"fees": acct.fees_paid, "slippage": acct.slippage_paid, "funding": ZERO,
                "realized_pnl": acct.realized_pnl})


__all__ = ["BacktestResult", "candle_rows", "make_risk_engine", "run_backtest"]
