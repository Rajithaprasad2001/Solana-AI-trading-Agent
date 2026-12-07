"""Smart Money Concepts (SMC) market-structure engine (Phase 6).

Deterministic and non-repainting: every object carries the close time of the
candle that confirmed it, and every later state change is timestamped, so the
analysis as of time t depends only on candles closed by t.

Analysis only: nothing in this package produces orders or trading signals,
and no SMC rule has been validated as profitable.

Rules: docs/SMC_RULES.md - overview and outputs: docs/SMC.md.
"""

from app.smc.chart import chart_objects
from app.smc.config import ENGINE_VERSION, SMCConfig
from app.smc.confluence import ConfluenceConfig, confluence_report
from app.smc.engine import SMCAnalysis, SMCEngine, SMCView
from app.smc.mtf import MultiTimeframeSMC

# SMCService (app.smc.service) is not imported here: it needs the exchange client.
__all__ = ["ENGINE_VERSION", "ConfluenceConfig", "MultiTimeframeSMC", "SMCAnalysis", "SMCConfig", "SMCEngine",
           "SMCView", "chart_objects", "confluence_report"]
