"""Paper trading (Phase 9): live Binance PUBLIC market data, the Phase 7 signal engine, the Phase 8
risk engine and the Phase 9 simulated execution, with a persistent virtual portfolio.
Never sends an exchange order: there is no authenticated exchange client anywhere in this
package. See docs/PAPER_TRADING.md.
"""

from app.paper.store import PaperStore, StoreError, StoreLocked
from app.paper.trader import PAPER_VERSION, LiveSignalProvider, PaperTrader

__all__ = ["LiveSignalProvider", "PAPER_VERSION", "PaperStore", "PaperTrader", "StoreError", "StoreLocked"]
