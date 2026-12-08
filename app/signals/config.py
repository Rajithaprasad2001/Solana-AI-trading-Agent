"""SignalConfig: every decision rule threshold, validated and hashed (rules R/G in docs/SIGNAL_RULES.md).

The defaults are hand-set a priori. None of them was tuned on market outcomes,
and none has a demonstrated trading edge: Phase 8 must evaluate them with a
pre-registered protocol before anything trades on them.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass

from app.data.timeframes import timeframe_to_ms
from app.ml.costs import CostModel

ENGINE_VERSION = "signals@1.0.0"

ML_MODES = ("off", "veto", "confirm", "signal")
CONFIDENCE_LEVELS = ("low", "medium", "high")
SMC_TRIGGERS = ("break", "liquidity_sweep", "order_block", "fvg")


@dataclass(frozen=True)
class SignalConfig:
    base_timeframe: str = "1h"
    higher_timeframes: tuple = ("4h", "1d")

    # G2 SMC (scores from app.smc.confluence with the HTF factor weighted 0: HTF has its own gate)
    smc_bias_threshold: float = 20.0         # net SMC confluence points needed for a directional bias
    require_trend_alignment: bool = True     # base trend (latest BOS/CHoCH) must point the same way
    triggers: tuple = SMC_TRIGGERS           # at least one fresh SMC event in the signal direction
    trigger_recent_bars: int = 24            # "fresh" = break/sweep within this many candles
    proximity_atr: float = 1.0               # OB/FVG counts if price is inside or within this many ATR
    block_premium_buys: bool = True          # no BUY in premium, no SELL in discount

    # G3 higher timeframes
    htf_min_agree: int = 1                   # HTF trends that must agree with the signal
    htf_max_oppose: int = 0                  # HTF trends allowed to oppose it

    # G4 ML (research candidate only)
    ml_mode: str = "veto"                    # off | veto | confirm | signal (veto: an unvalidated model may block, never create)
    # lean = P(direction) / (P(BUY) + P(SELL)): scale-free, so HOLD-heavy class-balanced models are comparable
    ml_min_lean: float = 0.55                # confirm: lean towards the signal direction at least this
    ml_conflict_lean: float = 0.55           # conflict: lean towards the OPPOSITE direction at least this
    ml_allow_in_sample: bool = False         # never use predictions on the model's own training period

    # G5 technical confirmation (features from the sol_ta schema; no indicator is recomputed)
    technical_min_confirmations: int = 3     # of 5 checks
    rsi_overbought: float = 70.0
    rsi_oversold: float = 30.0
    adx_min: float = 20.0

    # G6 volatility
    min_atr_pct: float = 0.0015              # below: market too quiet, costs dominate
    max_atr_pct: float = 0.05                # above: extreme
    max_vol_ratio: float = 2.5               # volatility_24 / volatility_168 above: volatility shock

    # G7 risk/reward
    stop_buffer_atr: float = 0.25            # stop = protective swing -/+ buffer x ATR
    min_stop_atr: float = 0.5                # closer stops are widened to this distance
    max_stop_atr: float = 4.0                # wider stops are invalid
    min_rr: float = 1.5                      # minimum NET reward:risk (after fees and slippage)
    min_reward_cost_multiple: float = 3.0    # gross reward must be at least this x round-trip cost
    fee_rate: float = CostModel().fee_rate
    slippage_rate: float = CostModel().slippage_rate

    # G8 confidence (count of strong evidence families, not an average)
    smc_strong_score: float = 50.0
    ml_strong_lean: float = 0.65
    rr_strong: float = 2.5
    min_confidence: str = "medium"

    # lifecycle
    expiry_bars: int = 3                     # a signal is valid for this many base candles after its close
    max_entry_drift_atr: float = 1.0         # ... and while price stays within this many ATR of the entry ref
    dedupe_window_bars: int = 168            # one signal per setup within this window

    def __post_init__(self) -> None:
        base = timeframe_to_ms(self.base_timeframe)
        for tf in self.higher_timeframes:
            if timeframe_to_ms(tf) <= base:
                raise ValueError(f"higher timeframe {tf} is not above {self.base_timeframe}")
        if self.ml_mode not in ML_MODES:
            raise ValueError(f"ml_mode must be one of {ML_MODES}")
        if self.min_confidence not in CONFIDENCE_LEVELS:
            raise ValueError(f"min_confidence must be one of {CONFIDENCE_LEVELS}")
        if not set(self.triggers) <= set(SMC_TRIGGERS) or not self.triggers:
            raise ValueError(f"triggers must be a non-empty subset of {SMC_TRIGGERS}")
        if not (0 <= self.htf_min_agree <= len(self.higher_timeframes)) or self.htf_max_oppose < 0:
            raise ValueError("htf_min_agree must be within 0..len(higher_timeframes), htf_max_oppose >= 0")
        if not (0.5 <= self.ml_min_lean < 1 and 0.5 <= self.ml_conflict_lean < 1 and 0.5 <= self.ml_strong_lean < 1):
            raise ValueError("ML lean thresholds must be in [0.5, 1)")
        if not (0 <= self.technical_min_confirmations <= 5):
            raise ValueError("technical_min_confirmations must be 0..5")
        if not (0 < self.min_stop_atr <= self.max_stop_atr) or self.stop_buffer_atr < 0:
            raise ValueError("need 0 < min_stop_atr <= max_stop_atr and stop_buffer_atr >= 0")
        if self.min_rr <= 0 or self.rr_strong < self.min_rr or self.min_reward_cost_multiple < 0:
            raise ValueError("need min_rr > 0, rr_strong >= min_rr, min_reward_cost_multiple >= 0")
        if self.min_atr_pct < 0 or self.max_atr_pct <= self.min_atr_pct or self.max_vol_ratio <= 0:
            raise ValueError("need 0 <= min_atr_pct < max_atr_pct and max_vol_ratio > 0")
        if self.expiry_bars < 1 or self.dedupe_window_bars < 1 or self.trigger_recent_bars < 1:
            raise ValueError("expiry_bars, dedupe_window_bars and trigger_recent_bars must be >= 1")
        if self.max_entry_drift_atr <= 0 or self.proximity_atr <= 0:
            raise ValueError("max_entry_drift_atr and proximity_atr must be > 0")
        CostModel(self.fee_rate, self.slippage_rate)  # validates the cost rates

    @property
    def costs(self) -> CostModel:
        return CostModel(self.fee_rate, self.slippage_rate)

    @property
    def uses_ml(self) -> bool:
        return self.ml_mode != "off"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["higher_timeframes"] = list(self.higher_timeframes)
        d["triggers"] = list(self.triggers)
        return d

    @property
    def id(self) -> str:
        body = {"engine_version": ENGINE_VERSION, **self.to_dict()}
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:12]
