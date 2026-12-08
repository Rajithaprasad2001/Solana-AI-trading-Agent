"""PaperTrader: live public market data -> signal engine -> risk engine -> simulated execution.

It runs the SAME ``Simulation`` as the backtester, one newly closed candle at a
time, and commits each candle atomically to ``PaperStore`` (SQLite, default) or
``PostgresPaperStore`` (opt-in, Phase 10). After a restart it continues from
the last committed candle; candles that closed while it was down are processed
in order (each with the signal decided at its own close), so the result equals
an uninterrupted run (tested). There is no exchange client here: orders are
simulated fills, never sent anywhere.

The kill switch starts DISABLED (Phase 8 default): until an operator enables
it, every signal is evaluated and rejected with ``kill_switch_disabled``, while
stops and targets of open positions are still managed.
"""

from __future__ import annotations

import time

from app.backtest.config import BacktestConfig
from app.backtest.events import ORDER_SUBMITTED, RISK_DECISION, EventLog
from app.backtest.execution import Candle
from app.backtest.simulation import Simulation
from app.data.timeframes import timeframe_to_ms
from app.paper.store import PaperStore, StoreError, wall_ms
from app.risk.config import InstrumentSpec, RiskConfig
from app.risk.engine import RiskEngine
from app.risk.killswitch import KillSwitch

PAPER_VERSION = "paper@1.0.0"


def _decision_summary(close_ts: int, item) -> dict:
    """Latest decision for monitoring; ``item`` is a SignalDecision, a Signal or None."""
    if item is None:
        return {"close_ts": close_ts, "status": "missing", "direction": None, "signal_id": None}
    sig = getattr(item, "signal", item) if hasattr(item, "status") else item
    status = getattr(item, "status", "evaluated")
    issues = [i.get("code") for i in getattr(item, "issues", [])][:5]
    if sig is None:
        return {"close_ts": close_ts, "status": status, "direction": None, "signal_id": None, "issues": issues}
    return {"close_ts": close_ts, "status": status, "direction": sig.direction, "signal_id": sig.signal_id,
            "entry_reference": sig.entry_reference, "stop_loss": sig.stop_loss, "take_profit": sig.take_profit,
            "risk_reward_net": sig.risk_reward_net, "confidence": (sig.confidence or {}).get("level"),
            "reasons": [r.get("code") for r in (sig.reasons or [])][:6], "issues": issues,
            "model_id": (sig.model or {}).get("model_id"), "engine_version": sig.engine_version,
            "config_id": sig.config_id}


def _signal_record(sig) -> dict | None:
    """Full signal (with its content hash) for stores that keep it (PostgreSQL)."""
    to_dict = getattr(sig, "to_dict", None)
    return to_dict() if to_dict is not None else None


def _signal_of(item):
    if item is None:
        return None
    return item.signal if hasattr(item, "status") else item


class PaperTrader:
    def __init__(self, store: PaperStore) -> None:
        self.store = store
        meta = store.meta()
        self.meta = meta
        self.config = BacktestConfig(**meta["backtest_config"])
        self.risk_config = RiskConfig(**meta["risk_config"])
        if self.config.id != meta["backtest_config_id"] or self.risk_config.id != meta["risk_config_id"]:
            raise StoreError("stored configuration does not reproduce its recorded ids")
        self.spec = InstrumentSpec(symbol=self.config.symbol, allow_short=self.config.is_futures)
        self.step_ms = timeframe_to_ms(self.config.timeframe)

    # ----------------------------------------------------------- creation
    @classmethod
    def create(cls, store: PaperStore, *, config: BacktestConfig | None = None, risk_config: RiskConfig | None = None,
               start_after_close_ts: int, strategy: str = "ml_smc", extra_meta: dict | None = None) -> PaperTrader:
        config = config or BacktestConfig()
        risk_config = risk_config or RiskConfig()
        sim = cls._new_sim(config, risk_config, KillSwitch(), strategy)
        rc = risk_config.to_dict()
        store.create({"paper_version": PAPER_VERSION, "mode": config.mode, "strategy": strategy,
                      "backtest_config": config.to_dict(), "backtest_config_id": config.id,
                      "risk_config": rc, "risk_config_id": risk_config.id, "symbol": config.symbol,
                      "start_after_close_ts": start_after_close_ts, "real_orders": False, **(extra_meta or {})},
                     sim.to_state(), start_after_close_ts)
        return cls(store)

    @staticmethod
    def _new_sim(config, risk_config, kill_switch, strategy) -> Simulation:
        spec = InstrumentSpec(symbol=config.symbol, allow_short=config.is_futures)
        engine = RiskEngine(risk_config, kill_switch=kill_switch, specs={config.symbol: spec})
        return Simulation(config, engine, strategy=strategy, spec=spec, log=EventLog())

    def simulation(self) -> tuple[int | None, Simulation]:
        last, state = self.store.load_state()
        sim = self._new_sim(self.config, self.risk_config, KillSwitch(), self.meta["strategy"])
        sim.load_state(state)
        return last, sim

    # ---------------------------------------------------------- processing
    def process(self, candles: list[Candle], decisions: dict, *, crash: str | None = None) -> dict:
        """Process newly closed candles (any already committed are skipped). ``decisions``: close ts ->
        SignalDecision / Signal / None. ``crash`` is a test hook (see PaperStore.commit_candle)."""
        done, skipped = 0, 0
        with self.store.exclusive():
            last, sim = self.simulation()
            for c in sorted(candles, key=lambda x: x.open_ts):
                if last is not None and c.close_ts <= last:
                    skipped += 1                       # already committed: never processed twice
                    continue
                if last is not None and c.open_ts < last:
                    raise StoreError(f"candle {c.open_ts} overlaps the last processed close {last}")
                sim.log.events.clear()
                n_trades = len(sim.closed_trades)
                item = decisions.get(c.close_ts)
                signal = _signal_of(item)
                sim.on_candle(c, signal)
                events = [e.to_dict() for e in sim.log.events]
                orders = [e for e in events if e["kind"] == ORDER_SUBMITTED]
                curve = sim.curve[-1]
                equity_row = (curve[0], str(curve[1]), str(curve[2]), str(curve[3]), str(curve[4]), curve[5])
                self.store.commit_candle(expected_last_ts=last, close_ts=c.close_ts, state=sim.to_state(),
                                         events=events, orders=orders, trades=sim.closed_trades[n_trades:],
                                         equity=equity_row, decision=_decision_summary(c.close_ts, item),
                                         signal=_signal_record(signal), fail_after=crash)
                sim.curve.clear()
                sim.closed_trades.clear()
                last = c.close_ts
                done += 1
        return {"processed": done, "skipped": skipped, "last_close_ts": last}

    # ------------------------------------------------------------- commands
    def command(self, action: str, *, by: str, reason: str, now_ms: int | None = None) -> dict:
        """enable | disable | kill | resume the persisted kill switch (paper mode only)."""
        now = now_ms or wall_ms()

        def mutate(state):
            ks = KillSwitch.from_dict(state["kill_switch"])
            if action == "enable":
                ks.enable(by=by, reason=reason, now_ms=now)
            elif action == "disable":
                ks.disable(by=by, reason=reason, now_ms=now)
            elif action == "kill":
                ks.kill(by=by, reason=reason, now_ms=now)
            elif action == "resume":
                ks.resume(by=by, reason=reason, now_ms=now)
            else:
                raise ValueError(f"unknown kill-switch action {action}")
            state["kill_switch"] = ks.to_dict()

        with self.store.exclusive():
            state = self.store.update_state(mutate, reason=f"{action}: {reason}")
        return {"state": state["kill_switch"]["state"], "halts": state["kill_switch"].get("halts")}

    # ------------------------------------------------------------ live loop
    def step(self, data, provider, *, now_ms: int | None = None) -> dict:
        """One live iteration: refresh public candles, process every candle closed since the last step."""
        from app.data.exchange import MarketDataUnavailable
        t0 = time.perf_counter()
        now = now_ms or data.source.now_ms()
        health = {"last_step_wall_ms": wall_ms(), "error": None}
        try:
            for tf in provider.timeframes:
                data.update(self.config.symbol, tf)
        except MarketDataUnavailable as exc:
            health["error"] = f"market data unavailable: {exc}"
        last, _ = self.store.load_state()
        df = data.get_candles(self.config.symbol, self.config.timeframe, start_ms=last)
        df = df[df["timestamp"] + self.step_ms <= now]
        rows = [Candle.from_row(int(r.timestamp), int(r.timestamp) + self.step_ms, r.open, r.high, r.low, r.close,
                                r.volume) for r in df.itertuples()]
        result = {"processed": 0, "skipped": 0, "last_close_ts": last}
        if rows:
            decisions = provider.decisions([c.close_ts for c in rows])
            result = self.process(rows, decisions)
        last = result["last_close_ts"]
        health.update(last_close_ts=last, data_lag_minutes=None if last is None else round((now - last) / 60000, 1),
                      stale=last is None or now - last > self.step_ms + 10 * 60_000,
                      step_seconds=round(time.perf_counter() - t0, 2), processed=result["processed"])
        self.store.set_health(health)
        return {**result, "health": health}


class LiveSignalProvider:
    """Signal decisions from the Phase 7 engine on the cached public candles (as of now)."""

    def __init__(self, data, *, ml_mode: str = "veto", symbol: str = "SOL/USDT") -> None:
        from app.signals.config import SignalConfig
        from app.signals.history import required_timeframes
        from app.signals.service import SignalService
        self.service = SignalService(data, SignalConfig(ml_mode=ml_mode))
        self.symbol = symbol
        self.timeframes = required_timeframes(self.service.config, self.service.schema)

    def decisions(self, close_ts: list[int]) -> dict:
        from app.signals.history import run_history
        if not close_ts:
            return {}
        ctx = self.service.context(self.symbol)
        step = self.service.engine.step
        first_open = min(close_ts) - step
        warm = first_open - self.service.config.dedupe_window_bars * step     # exact dedupe replay
        out = {d.as_of_ts: d for d in run_history(ctx, self.service.engine, start_ms=warm)}
        return {t: out.get(t) for t in close_ts}


def recent_risk_decision(store: PaperStore) -> dict | None:
    return store.latest_event(RISK_DECISION)


__all__ = ["LiveSignalProvider", "PAPER_VERSION", "PaperTrader", "recent_risk_decision"]
