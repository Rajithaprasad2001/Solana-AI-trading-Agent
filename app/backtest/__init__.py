"""Event-driven backtesting (Phase 9): realistic next-candle execution, spot/futures accounting,
the Phase 8 risk engine on every signal, pre-registered evaluation. Simulation only: nothing in
this package can reach an exchange. See docs/BACKTESTING.md and docs/EXECUTION_MODEL.md.
"""

from app.backtest.config import BACKTEST_ENGINE_VERSION, BacktestConfig
from app.backtest.engine import BacktestResult, run_backtest
from app.backtest.events import ChronologyError, EventLog
from app.backtest.execution import Candle
from app.backtest.simulation import Simulation

__all__ = ["BACKTEST_ENGINE_VERSION", "BacktestConfig", "BacktestResult", "Candle", "ChronologyError", "EventLog",
           "Simulation", "run_backtest"]
