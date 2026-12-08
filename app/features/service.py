"""FeatureService: connects the market data service to the feature pipeline.

- ``build_dataset``  full history (training / backtesting)
- ``latest``         live inference: only the minimum required history is
                     recomputed (``min_history_bars`` from the schema), and
                     the row must belong to the latest closed candle.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from app.data.service import MarketDataService
from app.data.timeframes import timeframe_to_ms
from app.features.pipeline import FeatureUnavailableError, build_feature_frame, inference_row
from app.features.schema import FeatureSchema, load_default_schema


@dataclass
class LatestFeatures:
    X: pd.DataFrame            # 1 row, schema order
    candle_open_ms: int        # base candle the row belongs to
    schema_id: str
    frame: pd.DataFrame        # the recomputed window (for inspection)


class FeatureService:
    def __init__(self, data: MarketDataService, schema: FeatureSchema | None = None) -> None:
        self.data = data
        self.schema = schema or load_default_schema()

    @property
    def timeframes(self) -> list[str]:
        return [self.schema.base_timeframe, *self.schema.context_timeframes]

    def build_dataset(self, symbol: str, *, refresh: bool = False) -> pd.DataFrame:
        if refresh:
            for tf in self.timeframes:
                self.data.update(symbol, tf)
        base = self.data.get_candles(symbol, self.schema.base_timeframe)
        ctx = {tf: self.data.get_candles(symbol, tf) for tf in self.schema.context_timeframes}
        return build_feature_frame(base, self.schema, ctx)

    def latest(self, symbol: str, *, refresh: bool = True) -> LatestFeatures:
        base_tf = self.schema.base_timeframe
        if refresh:
            for tf in self.timeframes:
                self.data.update(symbol, tf)

        base = self.data.get_candles(symbol, base_tf, limit=self.schema.min_history(base_tf))
        ctx = {
            tf: self.data.get_candles(symbol, tf, limit=self.schema.min_history(tf) + 1)
            for tf in self.schema.context_timeframes
        }
        if base.empty:
            raise FeatureUnavailableError(f"No {base_tf} candles cached for {symbol}.")

        # The row must be the most recent CLOSED base candle.
        step = timeframe_to_ms(base_tf)
        now = self.data.source.now_ms()
        expected = (now // step) * step - step
        frame = build_feature_frame(base, self.schema, ctx)
        X = inference_row(frame, self.schema, expected_timestamp=expected)
        return LatestFeatures(X=X, candle_open_ms=expected, schema_id=self.schema.id, frame=frame)
