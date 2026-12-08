"""Risk engine (Phase 8): position sizing, stops, targets, portfolio limits, drawdown and
daily-loss monitoring, cooldowns and a kill switch. Independent of the signal engine.

Research defaults only (not optimised); paper trading only. See docs/RISK.md and docs/RISK_CONFIG.md.
"""

from app.risk.config import DEFAULT_SPECS, RISK_ENGINE_VERSION, Costs, InstrumentSpec, RiskConfig
from app.risk.engine import RiskEngine, explain
from app.risk.killswitch import DISABLED, ENABLED, HALTED, KillSwitch, LiveTradingForbidden
from app.risk.money import RiskInputError
from app.risk.monitors import RiskMonitor, RiskState
from app.risk.portfolio import PortfolioState, Position
from app.risk.sizing import PositionSize, size_position

__all__ = ["DEFAULT_SPECS", "DISABLED", "ENABLED", "HALTED", "RISK_ENGINE_VERSION", "Costs", "InstrumentSpec",
           "KillSwitch", "LiveTradingForbidden", "PortfolioState", "Position", "PositionSize", "RiskConfig",
           "RiskEngine", "RiskInputError", "RiskMonitor", "RiskState", "explain", "size_position"]
