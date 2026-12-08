"""The frozen Phase 9 backtest protocol (human-readable version: docs/BACKTEST_PROTOCOL.md).

``protocol_document()`` collects every assumption that can change a result:
data snapshot and fingerprint, period boundaries, the strategy rules and their
config ids, costs, sizing, execution rules, metrics and the decision rule.
``lock()`` writes it with its sha256 to ``docs/reports/phase9_backtest_protocol.json``
BEFORE the test period is run; the runner refuses the test period unless the
current protocol hashes to the locked value. Changing anything after the lock
therefore needs a new, disclosed protocol version.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from app.backtest.config import BACKTEST_ENGINE_VERSION, BacktestConfig
from app.backtest.metrics import MIN_TRADES
from app.backtest.strategies import BASELINE_VERSION, EMA_PARAMS, ML_ONLY_PARAMS
from app.risk.config import RISK_ENGINE_VERSION, RiskConfig
from app.signals.config import ENGINE_VERSION as SIGNAL_ENGINE_VERSION, SignalConfig

PROTOCOL_VERSION = "phase9-backtest-protocol@1"
SNAPSHOT_PATH = "data/snapshots/phase5_ml.json"
SNAPSHOT_ID = "SOLUSDT-20261207T180000Z-00044c0789da"
SNAPSHOT_FINGERPRINT = "00044c0789dae92163416393dbbed7c82504dbe05a9902378af1ab123455f95a"
LOCK_PATH = Path("docs/reports/phase9_backtest_protocol.json")

# [start, end): candles whose open time >= start and close time <= end (UTC). Same blocks as Phase 5.
PERIODS = {
    "train": ("2023-01-19T15:00:00Z", "2025-06-03T20:00:00Z"),
    "validation": ("2025-06-03T20:00:00Z", "2026-03-06T16:00:00Z"),
    "test": ("2026-03-06T16:00:00Z", "2026-12-07T18:00:00Z"),
}
NON_ML = ("hold", "buy_and_hold", "ema_cross", "smc_only")
ALL = ("hold", "buy_and_hold", "ema_cross", "ml_only", "smc_only", "ml_smc")
WITH_SHORTS = ("ema_cross", "ml_only", "smc_only", "ml_smc")
# (period, mode) -> strategies. ML strategies only where the model is out of sample (test).
PLAN = {
    ("train", "spot"): NON_ML,
    ("validation", "spot"): NON_ML,
    ("test", "spot"): ALL,
    ("train", "futures"): ("ema_cross", "smc_only"),
    ("validation", "futures"): ("ema_cross", "smc_only"),
    ("test", "futures"): WITH_SHORTS,
}
# Diagnostic (never used for a verdict): the same runs with the account-level halts switched off
# (daily loss and drawdown limits at 99%), so that a strategy is not frozen by its own early losses and
# every signal it produces is traded. Separates "signal quality" from "account protection".
DIAGNOSTIC_VARIANT = {"name": "no_account_halts", "risk_overrides": {"max_daily_loss_pct": "0.99",
                                                                     "max_drawdown_pct": "0.99"},
                      "strategies": WITH_SHORTS, "periods": ("train", "validation", "test"),
                      "rule": "reported separately and labelled diagnostic; ML strategies on the test period only"}
VARIANTS = ("configured", "no_account_halts")


def risk_config_for(variant: str) -> RiskConfig:
    if variant == "configured":
        return RiskConfig()
    if variant == "no_account_halts":
        return RiskConfig(**DIAGNOSTIC_VARIANT["risk_overrides"])
    raise ValueError(f"unknown variant {variant}")


PRIMARY = {"period": "test", "mode": "spot", "strategy": "ml_smc",
           "hypothesis": "the default Phase 7 configuration (SMC + ML veto), executed through the Phase 8 risk "
                         "engine in spot mode, has a positive expected net R per trade on the test period"}
ML_MODEL_RULE = ("app.signals.ml_source.select_default_candidate: highest VALIDATION balanced accuracy among "
                 "registered candidates (Phase 7 rule, test results play no part)")
EXPECTED_ML_MODEL = "random_forest-v1-20261207T183933Z"


def protocol_document() -> dict:
    spot, fut = BacktestConfig(), BacktestConfig(mode="futures")
    risk = RiskConfig()
    veto, off = SignalConfig(ml_mode="veto"), SignalConfig(ml_mode="off")
    return {
        "protocol_version": PROTOCOL_VERSION,
        "engines": {"backtest": BACKTEST_ENGINE_VERSION, "risk": RISK_ENGINE_VERSION,
                    "signals": SIGNAL_ENGINE_VERSION, "baselines": BASELINE_VERSION},
        "data": {"snapshot": SNAPSHOT_PATH, "snapshot_id": SNAPSHOT_ID, "fingerprint": SNAPSHOT_FINGERPRINT,
                 "symbol": "SOL/USDT", "source": "Binance public klines", "base_timeframe": "1h",
                 "context_timeframes": ["4h", "1d"]},
        "periods": {k: {"start": a, "end": b} for k, (a, b) in PERIODS.items()},
        "period_rule": "candles with open time >= start and close time <= end; each run starts flat with "
                       "10,000 USDT and closes open positions at the last close",
        "ml": {"model_rule": ML_MODEL_RULE, "expected_model": EXPECTED_ML_MODEL,
               "in_sample_rule": "ML strategies are run only on the test period: the registered model was "
                                 "refit on train+validation (Phase 5), so earlier periods are in-sample"},
        "plan": {f"{p}/{m}": list(v) for (p, m), v in PLAN.items()},
        "primary": PRIMARY,
        "diagnostic_variant": {**DIAGNOSTIC_VARIANT, "risk_config_id": risk_config_for("no_account_halts").id},
        "strategies": {
            "hold": "no trades",
            "buy_and_hold": "all cash into SOL at the first open (fee + slippage), sold at the last close; "
                            "not risk-managed; spot accounting in both modes",
            "ema_cross": EMA_PARAMS,
            "ml_only": ML_ONLY_PARAMS,
            "smc_only": {"signal_config_id": off.id, "ml_mode": "off"},
            "ml_smc": {"signal_config_id": veto.id, "ml_mode": "veto"},
        },
        "signal_config": veto.to_dict(),
        "risk_config": {"id": risk.id, **risk.to_dict()},
        "backtest_config": {"spot": {"id": spot.id, **spot.to_dict()}, "futures": {"id": fut.id, **fut.to_dict()}},
        "execution": "docs/EXECUTION_MODEL.md rules E1-E11: next-candle fills, adverse slippage, gaps fill at the "
                     "open, stop first when stop and target share a candle, targets need a trade-through",
        "metrics": ["net/gross return", "trades, win rate, profit factor, average win/loss, expectancy (money, R)",
                    "max drawdown, Sharpe, Sortino, Calmar (daily, 365)", "holding time, consecutive losses",
                    "fees, slippage, funding", "long/short split", "monthly returns, daily PnL, R distribution",
                    "bootstrap 95% intervals of mean R and mean return per trade; block-bootstrap Sharpe interval"],
        "decision_rule": {"min_trades": MIN_TRADES,
                          "evidence": "positive expectancy only if trades >= 30 AND the 95% bootstrap interval of "
                                      "the mean R is above 0 AND the net return is > 0",
                          "no_selection": "no strategy is selected or tuned on the test period; every result is "
                                          "reported; a failed primary hypothesis is reported as such"},
        "forbidden": ["changing any parameter after seeing test results",
                      "modifying Phase 5/7 reports, the registered models or ai/sol_model.joblib"],
    }


def protocol_hash(doc: dict | None = None) -> str:
    doc = doc or protocol_document()
    return hashlib.sha256(json.dumps(doc, sort_keys=True, default=str).encode()).hexdigest()


class ProtocolError(RuntimeError):
    pass


def lock(path: Path = LOCK_PATH) -> dict:
    doc = protocol_document()
    h = protocol_hash(doc)
    if path.exists():
        old = json.loads(path.read_text())
        if old["sha256"] != h:
            raise ProtocolError(f"{path} is locked with {old['sha256'][:12]}; the current protocol is {h[:12]}. "
                                "A changed protocol needs a new version, not an overwrite.")
        return old
    body = {"sha256": h, "locked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "protocol": doc}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body, indent=1, sort_keys=True, default=str) + "\n")
    return body


def check_lock(path: Path = LOCK_PATH) -> str:
    if not path.exists():
        raise ProtocolError(f"the test period needs a locked protocol: run `python -m app.backtest protocol --lock` "
                            f"first ({path} missing)")
    locked = json.loads(path.read_text())["sha256"]
    now = protocol_hash()
    if locked != now:
        raise ProtocolError(f"protocol changed since it was locked ({locked[:12]} -> {now[:12]})")
    return locked


__all__ = ["DIAGNOSTIC_VARIANT", "VARIANTS", "risk_config_for", "LOCK_PATH", "PERIODS", "PLAN", "PRIMARY", "PROTOCOL_VERSION", "ProtocolError", "check_lock", "lock",
           "protocol_document", "protocol_hash"]
