"""Runs the pre-registered plan on the pinned snapshot, and the real-data look-ahead check.

Data come only from the read-only snapshot named in the protocol (its
fingerprint is checked). Strategies are built once per process and shared by
every period and mode, so every run sees the same signals.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import time
from pathlib import Path

from app.backtest.config import BacktestConfig
from app.backtest.engine import run_backtest
from app.backtest.metrics import compute_metrics, daily_equity, drawdown_stats
from app.backtest.protocol import (DIAGNOSTIC_VARIANT, EXPECTED_ML_MODEL, PERIODS, PLAN, SNAPSHOT_FINGERPRINT,
                                   SNAPSHOT_PATH, ProtocolError, check_lock, protocol_hash, risk_config_for)
from app.backtest.strategies import (BuyAndHold, HoldStrategy, SignalEngineStrategy, ema_cross_strategy,
                                     feature_frame, ml_only_strategy)
from app.data.snapshot import iso_utc, parse_utc
from app.signals.config import SignalConfig


def git_commit() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5,
                              check=True).stdout.strip() or None
    except Exception:
        return None


class Workspace:
    def __init__(self, snapshot_path: str = SNAPSHOT_PATH, symbol: str = "SOL/USDT", *, data=None) -> None:
        from app.config import get_settings
        from app.data.service import build_default_service
        from app.data.snapshot import SnapshotMarketData, load_snapshot
        from app.features.schema import load_default_schema
        from app.signals.history import required_timeframes

        self.symbol = symbol
        if data is None:
            snap = load_snapshot(snapshot_path)
            if snap.fingerprint != SNAPSHOT_FINGERPRINT:
                raise ProtocolError(f"snapshot fingerprint {snap.fingerprint[:12]} != protocol "
                                    f"{SNAPSHOT_FINGERPRINT[:12]}")
            data = SnapshotMarketData(build_default_service(get_settings()), snap)
        self.data = data
        self.snapshot = getattr(data, "snapshot", None)
        self.schema = load_default_schema()
        self.timeframes = required_timeframes(SignalConfig(), self.schema)
        self.candles = {tf: data.get_candles(symbol, tf) for tf in self.timeframes}
        self._strategies: dict = {}
        self._frame = None
        self._ml = None
        self.timings: dict = {}

    @property
    def frame(self):
        if self._frame is None:
            t = time.perf_counter()
            self._frame = feature_frame(self.candles, self.schema)
            self.timings["feature_frame_s"] = round(time.perf_counter() - t, 2)
        return self._frame

    def ml_source(self):
        if self._ml is None:
            from app.ml.registry import ModelRegistry
            from app.signals.ml_source import RegistryMLSource, select_default_candidate
            reg = ModelRegistry()
            model_id = select_default_candidate(reg, self.schema)
            if model_id != EXPECTED_ML_MODEL:
                raise ProtocolError(f"selection rule picked {model_id}, protocol expects {EXPECTED_ML_MODEL}")
            self._ml = (RegistryMLSource(reg, model_id, self.schema),
                        int(reg.metadata(model_id)["label_config"]["horizon_bars"]))
        return self._ml

    def strategy(self, name: str):
        if name in self._strategies:
            return self._strategies[name]
        t = time.perf_counter()
        c1h = self.candles["1h"]
        if name == "hold":
            st = HoldStrategy()
        elif name == "buy_and_hold":
            st = BuyAndHold()
        elif name == "ema_cross":
            st = ema_cross_strategy(self.frame, c1h, self.schema, symbol=self.symbol)
        elif name == "ml_only":
            src, horizon = self.ml_source()
            st = ml_only_strategy(self.frame, c1h, self.schema, src, horizon, symbol=self.symbol)
        elif name in ("smc_only", "ml_smc"):
            from app.signals.service import SignalService
            mode = "off" if name == "smc_only" else "veto"
            kw = {"ml_source": self.ml_source()[0]} if mode != "off" else {}
            svc = SignalService(self.data, SignalConfig(ml_mode=mode), schema=self.schema, **kw)
            decisions = svc.history(self.symbol)
            st = SignalEngineStrategy(name, decisions, info={
                "ml_mode": mode, "signal_config_id": svc.config.id,
                "model_id": svc.ml_source.info["model_id"] if svc.ml_source else None,
                "decisions": len(decisions)})
        else:
            raise ValueError(f"unknown strategy {name}")
        self.timings[f"{name}_signals_s"] = round(time.perf_counter() - t, 2)
        self._strategies[name] = st
        return st


def summarize(result, *, keep_trades: bool) -> dict:
    m = compute_metrics(result)
    daily = daily_equity(result.curve, result.initial_balance, result.start_ms)
    out = {
        "strategy": result.strategy, "mode": result.config.mode, "backtest_config_id": result.config.id,
        "risk_config_id": result.risk_config_id, "start": iso_utc(result.start_ms), "end": iso_utc(result.end_ms),
        "candles": result.candles, "seconds": round(result.seconds, 2), "result_fingerprint": result.fingerprint(),
        "metrics": m, "drawdown": drawdown_stats(result.curve), "stats": result.stats,
        "order_rejections": result.rejections, "risk_rejections": result.risk_rejections,
        "first_rejection": {k: iso_utc(v) for k, v in result.first_rejection.items()},
        "event_counts": result.event_counts,
        "kill_switch": {"state": result.kill_switch.get("state"), "halts": result.kill_switch.get("halts"),
                        "halt_events": [e for e in result.kill_switch.get("events", []) if e.get("event") == "halt"][:20]},
        "strategy_info": result.strategy_info,
        "daily_equity": {k.strftime("%Y-%m-%d"): round(float(v), 2) for k, v in daily.items()},
    }
    if keep_trades:
        out["trades"] = result.trades
    return out


def run_plan(ws: Workspace, periods: list[str], modes: list[str], strategies: list[str] | None = None,
             *, variant: str = "configured", require_lock_for_test: bool = True) -> dict:
    lock_hash = None
    if "test" in periods and require_lock_for_test:
        lock_hash = check_lock()
    runs = []
    for period in periods:
        start, end = (parse_utc(x) for x in PERIODS[period])
        for mode in modes:
            names = [s for s in PLAN[(period, mode)] if strategies is None or s in strategies]
            if variant != "configured":
                names = [s for s in names if s in DIAGNOSTIC_VARIANT["strategies"]]
            cfg = BacktestConfig(mode=mode)
            for name in names:
                st = ws.strategy(name)
                res = run_backtest(ws.candles["1h"], st, config=cfg, risk_config=risk_config_for(variant),
                                   start_ms=start, end_ms=end)
                summary = summarize(res, keep_trades=True)
                summary["period"], summary["variant"] = period, variant
                summary["experiment_id"] = hashlib.sha256(json.dumps(
                    [protocol_hash(), name, period, mode, variant, SNAPSHOT_FINGERPRINT], sort_keys=True).encode()
                ).hexdigest()[:16]
                runs.append(summary)
                m = summary["metrics"]
                print(f"{variant[:10]:<10} {period:<10} {mode:<7} {name:<13} trades {m['trades']:>4}  net {m['net_return']:+.4f}  "
                      f"maxDD {m['max_drawdown']:.4f}  {m['verdict']['code']}  ({summary['seconds']}s)", flush=True)
    return {"variant": variant, "protocol_sha256": protocol_hash(), "protocol_locked_sha256": lock_hash, "git_commit": git_commit(),
            "snapshot_id": ws.snapshot.snapshot_id if ws.snapshot else None,
            "snapshot_fingerprint": ws.snapshot.fingerprint if ws.snapshot else None,
            "timings": ws.timings, "runs": runs}


def lookahead_check(ws: Workspace, *, strategy: str = "smc_only", period: str = "validation", cuts: int = 3,
                    mode: str = "spot") -> dict:
    """Real-data check: a run on data truncated at a cut T (signals recomputed from the truncated data)
    must reproduce every event and equity point before T of the run on the full data."""
    from app.backtest.strategies import SignalEngineStrategy
    from app.data.snapshot import bound_candles
    from app.signals.engine import SignalEngine
    from app.signals.history import build_context, run_history

    start, end = (parse_utc(x) for x in PERIODS[period])
    cfg = BacktestConfig(mode=mode)
    full = run_backtest(ws.candles["1h"], ws.strategy(strategy), config=cfg, start_ms=start, end_ms=end)
    step = 3_600_000
    span = (end - start) // step
    out = []
    for k in range(1, cuts + 1):
        cut = start + (span * k // (cuts + 1)) * step
        engine = SignalEngine(SignalConfig(ml_mode="off"))
        trunc = {tf: bound_candles(df, tf, cut) for tf, df in ws.candles.items()}
        ctx = build_context(trunc, ws.symbol, engine, schema=ws.schema, as_of_ts=cut)
        # passes older than the dedupe window cannot affect a decision: replaying the window is exact
        warm = start - engine.config.dedupe_window_bars * step
        st = SignalEngineStrategy(strategy, run_history(ctx, engine, start_ms=warm), info={})
        part = run_backtest(trunc["1h"], st, config=cfg, start_ms=start, end_ms=cut)
        ev_full = [e for e in full.events if e["ts"] < cut]
        ev_part = [e for e in part.events if e["ts"] < cut]
        cv_full = [(c[0], str(c[1])) for c in full.curve if c[0] < cut]
        cv_part = [(c[0], str(c[1])) for c in part.curve if c[0] < cut]
        out.append({"cut": iso_utc(cut), "events_compared": len(ev_full), "curve_points": len(cv_full),
                    "events_equal": ev_full == ev_part, "curve_equal": cv_full == cv_part})
    again = run_backtest(ws.candles["1h"], ws.strategy(strategy), config=cfg, start_ms=start, end_ms=end)
    return {"strategy": strategy, "period": period, "mode": mode, "cuts": out,
            "deterministic_replay": again.fingerprint() == full.fingerprint(),
            "passed": all(c["events_equal"] and c["curve_equal"] for c in out) and
            again.fingerprint() == full.fingerprint()}


def write_json(obj: dict, path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, indent=1, default=str) + "\n")
    return p


__all__ = ["Workspace", "git_commit", "lookahead_check", "run_plan", "summarize", "write_json"]
