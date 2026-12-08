"""Real-data regression: SOL/USDT 1h 2025 Q1 (4h/1d resampled from it), ML off, default rules.

Pins the decision series so that any change in signal behaviour is visible. A
deliberate rule change must bump ENGINE_VERSION and regenerate the golden file:

    docker compose run --rm dev python -m tests.signals.test_regression --update
"""

import collections
import json
import sys
from pathlib import Path

import pandas as pd

from app.signals import ENGINE_VERSION, SignalConfig, SignalEngine
from app.signals.history import build_context, run_history
from tests.features.helpers import resample

FIXTURE = Path("tests/fixtures/smc_sol_usdt_1h_2025q1.csv")
GOLDEN = Path("tests/fixtures/signals_golden_1h_2025q1.json")
SYMBOL = "SOL/USDT"


def compute() -> dict:
    base = pd.read_csv(FIXTURE)
    candles = {"1h": base, "4h": resample(base, "1h", "4h"), "1d": resample(base, "1h", "1d")}
    eng = SignalEngine(SignalConfig(ml_mode="off"))
    decisions = run_history(build_context(candles, SYMBOL, eng), eng)
    status = collections.Counter(d.status for d in decisions)
    direction = collections.Counter(d.signal.direction for d in decisions if d.signal)
    issues = collections.Counter(i["code"] for d in decisions for i in d.issues)
    reasons = collections.Counter(r["code"] for d in decisions if d.signal for r in d.signal.reasons)
    signals = [{"as_of_ts": d.as_of_ts, "direction": d.signal.direction, "entry": d.signal.entry_reference,
                "stop_loss": round(d.signal.stop_loss, 6), "take_profit": d.signal.take_profit,
                "risk_reward_net": d.signal.risk_reward_net, "confidence": d.signal.confidence["level"],
                "setup": d.signal.setup["key"], "content_hash": d.signal.content_hash}
               for d in decisions if d.signal and d.signal.is_actionable]
    return {"engine_version": ENGINE_VERSION, "config_id": eng.config.id, "decisions": len(decisions),
            "status": dict(sorted(status.items())), "direction": dict(sorted(direction.items())),
            "issues": dict(sorted(issues.items())), "reasons": dict(sorted(reasons.items())), "signals": signals}


def test_signal_series_matches_golden():
    got, want = compute(), json.loads(GOLDEN.read_text())
    assert got["engine_version"] == want["engine_version"], "engine version changed: regenerate the golden file"
    for key in ("config_id", "decisions", "status", "direction", "issues", "reasons"):
        assert got[key] == want[key], key
    assert got["signals"] == want["signals"]


def test_golden_series_is_meaningful():
    want = json.loads(GOLDEN.read_text())
    assert want["direction"].get("BUY", 0) + want["direction"].get("SELL", 0) >= 2
    assert want["status"].get("unavailable", 0) > 0          # warm-up: no signal without valid data


if __name__ == "__main__":
    if "--update" in sys.argv:
        GOLDEN.write_text(json.dumps(compute(), indent=1) + "\n")
        print(f"wrote {GOLDEN}")
