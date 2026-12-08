"""Signal engine (Phase 7): BUY / SELL / HOLD analysis records from SMC, ML, technical,
multi-timeframe, volatility and risk/reward evidence. Signals are never orders.

See docs/SIGNALS.md and docs/SIGNAL_RULES.md.
"""

from app.signals.config import ENGINE_VERSION, SignalConfig
from app.signals.engine import SignalEngine, SignalInputs
from app.signals.types import BUY, HOLD, SELL, MLPrediction, Signal, SignalDecision

__all__ = ["BUY", "ENGINE_VERSION", "HOLD", "MLPrediction", "SELL", "Signal", "SignalConfig", "SignalDecision",
           "SignalEngine", "SignalInputs"]
