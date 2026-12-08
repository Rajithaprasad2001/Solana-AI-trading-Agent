"""SignalService: market data + features + SMC + ML -> signal decisions.

Candles come only from MarketDataService or a read-only ``SnapshotMarketData``
(fixed historical boundary). Every computation is cut at the service clock
(``data.source.now_ms()``: real time live, the snapshot end historically), so
no candle that had not closed by then can be used. Analysis only: nothing here
creates orders; see ``app.signals.interfaces`` for the Phase 8 risk contract.
"""

from __future__ import annotations

from app.data.snapshot import SnapshotMarketData
from app.features.schema import FeatureSchema, load_default_schema
from app.ml.registry import ModelRegistry
from app.signals.config import SignalConfig
from app.signals.engine import SignalEngine
from app.signals.history import SignalContext, build_context, latest_decision, required_timeframes, run_history
from app.signals.ml_source import RegistryMLSource, select_default_candidate
from app.signals.types import SignalDecision
from app.smc.config import SMCConfig


class SignalService:
    def __init__(self, data, config: SignalConfig | None = None, *, smc_config: SMCConfig | None = None,
                 schema: FeatureSchema | None = None, registry: ModelRegistry | None = None,
                 ml_model_id: str | None = None, ml_source=None) -> None:
        self.data = data
        self.engine = SignalEngine(config)
        self.schema = schema or load_default_schema()
        self.smc_config = smc_config
        self.ml_source = ml_source
        if self.ml_source is None and self.engine.config.uses_ml:
            registry = registry or ModelRegistry()
            model_id = ml_model_id or select_default_candidate(registry, self.schema)
            self.ml_source = RegistryMLSource(registry, model_id, self.schema)

    @property
    def config(self) -> SignalConfig:
        return self.engine.config

    def provenance(self) -> dict:
        out = {"data_source": self.data.source.name}
        if isinstance(self.data, SnapshotMarketData):
            out["snapshot_id"] = self.data.snapshot.snapshot_id
            out["snapshot_fingerprint"] = self.data.snapshot.fingerprint
        return out

    def context(self, symbol: str, *, refresh: bool = False) -> SignalContext:
        tfs = required_timeframes(self.config, self.schema)
        if refresh:
            for tf in tfs:
                self.data.update(symbol, tf)
        now = self.data.source.now_ms()
        candles = {tf: self.data.get_candles(symbol, tf) for tf in tfs}
        return build_context(candles, symbol, self.engine, schema=self.schema, smc_config=self.smc_config,
                             ml_source=self.ml_source, as_of_ts=now, provenance=self.provenance())

    def latest(self, symbol: str, *, refresh: bool = False) -> SignalDecision:
        """Decision at the latest closed base candle; 'unavailable' if that candle is not cached."""
        ctx = self.context(symbol, refresh=refresh)
        return latest_decision(ctx, self.engine, self.data.source.now_ms())

    def history(self, symbol: str, *, start_ms: int | None = None) -> list[SignalDecision]:
        return run_history(self.context(symbol), self.engine, start_ms=start_ms)
