"""Hand-built inputs for signal-engine tests.

The base timeframe is a hand-built SMC scenario (tests/smc/helpers: 50 flat
candles, then the rows below). Feature rows and ML probabilities are given
explicitly, and higher-timeframe views are built with a chosen trend, so every
gate can be driven independently.

LONG_SETUP (1h, SMCConfig 2/2): swing high 112 (row 2, buy-side liquidity left
untouched), swing low 101 (row 6), lower high 104.5 (row 9), higher low 102.5
(row 12), close 105.2 above 104.5 on row 15 -> bullish BOS. Decision at the
close of row 15: entry 105.2, stop below 102.5, target the 112 BSL.
"""

from __future__ import annotations

from app.signals.config import SignalConfig
from app.signals.engine import SignalEngine, SignalInputs
from app.signals.types import MLPrediction
from app.smc.engine import SMCView
from tests.smc.helpers import SMALL, SYMBOL, analyze, close_ts, mirror, ts

LONG_SETUP = [
    (100.0, 104.0, 99.8, 103.8),
    (103.8, 108.0, 103.5, 107.6),
    (107.6, 112.0, 107.2, 110.5),
    (110.5, 110.8, 106.0, 106.5),
    (106.5, 107.0, 103.0, 103.4),
    (103.4, 103.8, 101.5, 102.0),
    (102.0, 102.4, 101.0, 101.8),
    (101.8, 103.0, 101.4, 102.8),
    (102.8, 104.0, 102.5, 103.8),
    (103.8, 104.5, 103.2, 103.6),
    (103.6, 103.9, 102.9, 103.1),
    (103.1, 103.4, 102.6, 102.8),
    (102.8, 103.0, 102.5, 102.9),
    (102.9, 103.8, 102.7, 103.6),
    (103.6, 104.3, 103.4, 104.1),
    (104.1, 105.4, 104.0, 105.2),
]
SHORT_SETUP = mirror(LONG_SETUP)
DECISION_ROW = 15
SCHEMA_ID = "sol_ta@1.0.0#3eaf836965d6"

BULL_FEATURES = {"ema_spread_20_50": 0.01, "macd_hist_pct": 0.001, "di_spread_14": 8.0, "rsi_14": 60.0,
                 "adx_14": 28.0, "atr_pct_14": 0.012, "volatility_24": 0.010, "volatility_168": 0.009,
                 "bb_width_pct_20": 0.04}
BEAR_FEATURES = {**BULL_FEATURES, "ema_spread_20_50": -0.01, "macd_hist_pct": -0.001, "di_spread_14": -8.0,
                 "rsi_14": 40.0}

MODEL = {"model_id": "test-model-v1", "model_version": 1, "algorithm": "test", "status": "candidate",
         "research_only": True, "feature_schema_id": SCHEMA_ID, "confidence_threshold": 0.45,
         "training_seen_until_ts": 0}


def ml(p_sell=0.30, p_hold=0.40, p_buy=0.30, out_of_sample=True, **model) -> MLPrediction:
    return MLPrediction(p_sell, p_hold, p_buy, {**MODEL, **model}, out_of_sample)


def htf_view(tf: str, trend: str | None, as_of: int, step: int) -> SMCView:
    """A higher-timeframe view whose latest candle is the last one closed by ``as_of``."""
    last = (as_of // step) * step - step
    return SMCView(symbol=SYMBOL, timeframe=tf, as_of_ts=as_of, engine_version="test", config_id="test",
                   last_index=0, last_candle_ts=last, last_close=100.0, atr=1.0, trend=trend, last_break=None,
                   dealing_range=None, zone={"zone": "undefined"}, objects={})


def inputs(rows=LONG_SETUP, row=DECISION_ROW, *, features=BULL_FEATURES, htf=("bullish", "bullish"),
           prediction="default", **kw) -> SignalInputs:
    a = analyze(rows, SMALL)
    as_of = close_ts(row)
    views = {tf: htf_view(tf, trend, as_of, step)
             for (tf, step), trend in zip((("4h", 4 * 3_600_000), ("1d", 86_400_000)), htf)}
    return SignalInputs(symbol=SYMBOL, timeframe="1h", as_of_ts=as_of, candle_open_ts=ts(row),
                        base_view=a.as_of(as_of), htf_views=views, features=dict(features) if features else None,
                        feature_schema_id=SCHEMA_ID, ml=ml() if prediction == "default" else prediction, **kw)


def engine(**cfg) -> SignalEngine:
    return SignalEngine(SignalConfig(**cfg))


def codes(decision, direction: str | None = None) -> set[str]:
    """Reason codes of a decision (optionally only those about one candidate direction)."""
    return {r["code"] for r in decision.signal.reasons if direction is None or r.get("direction") == direction}
