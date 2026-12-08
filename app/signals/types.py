"""Signal data objects. A Signal is an analysis record, never an order.

Timestamps are UTC epoch milliseconds. ``signal_ts`` is the CLOSE time of the
decision candle: the first moment every input of the signal was known.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from app.data.snapshot import iso_utc

BUY, SELL, HOLD = "BUY", "SELL", "HOLD"
DIRECTION_WORD = {BUY: "bullish", SELL: "bearish"}
OPPOSITE = {BUY: SELL, SELL: BUY}

DISCLAIMER = ("Analysis output, not an order and not investment advice. A signal must pass independent risk "
              "validation before any paper execution. No rule or model behind it has a demonstrated trading "
              "edge (Phase 5: no proven edge; Phase 6: SMC rules not evaluated for profitability).")


def canonical_hash(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


@dataclass(frozen=True)
class Gate:
    """One decision rule applied to one direction."""
    name: str
    passed: bool
    reason: str
    code: str = ""          # reason code when the gate fails (e.g. "invalid_risk_reward")
    value: object = None

    def to_dict(self) -> dict:
        return {"name": self.name, "passed": self.passed, "code": self.code if not self.passed else "",
                "reason": self.reason, "value": self.value}


@dataclass(frozen=True)
class MLPrediction:
    """Class probabilities of a registered research-candidate model for one decision candle."""
    p_sell: float
    p_hold: float
    p_buy: float
    model: dict                     # model_id, model_version, algorithm, status, feature_schema_id, threshold, ...
    out_of_sample: bool             # False if the candle lies inside the model's training period

    def p(self, direction: str) -> float:
        return {BUY: self.p_buy, SELL: self.p_sell, HOLD: self.p_hold}[direction]

    @property
    def predicted(self) -> str:
        probs = {SELL: self.p_sell, HOLD: self.p_hold, BUY: self.p_buy}
        return max(probs, key=probs.get)

    def to_dict(self) -> dict:
        return {"probabilities": {SELL: self.p_sell, HOLD: self.p_hold, BUY: self.p_buy},
                "predicted": self.predicted, "out_of_sample": self.out_of_sample, **self.model}


@dataclass(frozen=True)
class Signal:
    """BUY / SELL / HOLD at one decision candle, with every input that produced it.

    Deliberately not executable: no quantity, no order type, no exchange fields.
    Phase 8 risk validation turns an approved signal into a paper order intent.
    """
    signal_id: str
    symbol: str
    timeframe: str
    direction: str                      # BUY | SELL | HOLD
    signal_ts: int                      # close time of the decision candle
    candle_open_ts: int
    valid_until_ts: int | None          # BUY/SELL only
    entry_reference: float              # close of the decision candle
    stop_loss: float | None
    take_profit: float | None
    risk_reward: float | None           # gross (price distances)
    risk_reward_net: float | None       # after fees and slippage on both legs
    confidence: dict
    evidence: list
    invalidation: list
    reasons: list                       # why HOLD (or notes for BUY/SELL)
    model: dict | None                  # ML model id/version/status, or None when ML is off
    feature_schema_id: str
    smc_context: dict
    htf_confirmation: dict
    technical: dict
    volatility: dict
    setup: dict                         # anchor of the setup (used for duplicate detection) + levels
    inputs: dict                        # last candle used per timeframe, data provenance
    engine_version: str
    config_id: str
    executable: bool = False            # never True: signals are not orders
    disclaimer: str = DISCLAIMER
    rejected: list = field(default_factory=list)   # HOLD: candidate directions and the gates they failed

    @property
    def is_actionable(self) -> bool:
        return self.direction in (BUY, SELL)

    def body(self) -> dict:
        return {
            "signal_id": self.signal_id, "symbol": self.symbol, "timeframe": self.timeframe,
            "direction": self.direction, "signal_ts": self.signal_ts, "signal_time": iso_utc(self.signal_ts),
            "candle_open_ts": self.candle_open_ts, "valid_until_ts": self.valid_until_ts,
            "valid_until": iso_utc(self.valid_until_ts), "entry_reference": self.entry_reference,
            "stop_loss": self.stop_loss, "take_profit": self.take_profit, "risk_reward": self.risk_reward,
            "risk_reward_net": self.risk_reward_net, "confidence": self.confidence, "evidence": self.evidence,
            "invalidation": self.invalidation, "reasons": self.reasons, "model": self.model,
            "feature_schema_id": self.feature_schema_id, "smc_context": self.smc_context,
            "htf_confirmation": self.htf_confirmation, "technical": self.technical, "volatility": self.volatility,
            "setup": self.setup, "inputs": self.inputs, "engine_version": self.engine_version,
            "config_id": self.config_id, "executable": self.executable, "rejected": self.rejected,
            "disclaimer": self.disclaimer,
        }

    @property
    def content_hash(self) -> str:
        """sha256 of the canonical content: lets a risk decision prove which exact signal it approved."""
        return canonical_hash(self.body())

    def to_dict(self) -> dict:
        return {**self.body(), "content_hash": self.content_hash}


@dataclass(frozen=True)
class SignalDecision:
    """Outcome of one evaluation. ``signal`` is None when required data was unavailable or invalid."""
    symbol: str
    timeframe: str
    as_of_ts: int
    status: str                          # "evaluated" | "unavailable"
    signal: Signal | None
    issues: list                         # data problems (status "unavailable")
    passed: dict                         # direction -> setup anchor id, for directions that passed every gate

    @property
    def direction(self) -> str | None:
        return self.signal.direction if self.signal else None

    def to_dict(self) -> dict:
        return {"symbol": self.symbol, "timeframe": self.timeframe, "as_of_ts": self.as_of_ts,
                "as_of": iso_utc(self.as_of_ts), "status": self.status, "issues": self.issues,
                "passed": self.passed, "signal": self.signal.to_dict() if self.signal else None}
