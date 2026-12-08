"""SMC engine parameters.

Every rule that uses these values is specified in docs/SMC_RULES.md; the
section numbers there (S, B, F, O, L, P) are referenced in the code.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass

ENGINE_VERSION = "smc@1.0.0"


@dataclass(frozen=True)
class SMCConfig:
    # S - swings (pivots). Confirmation delay = swing_right bars.
    swing_left: int = 5
    swing_right: int = 5
    # B - structure breaks: "close" = candle close beyond the swing, "wick" = high/low beyond.
    break_mode: str = "close"
    # Volatility normalisation: Wilder ATR from app.features.indicators, per contiguous segment.
    atr_period: int = 14
    atr_warmup_tolerance: float = 0.05  # seed weight < 5% -> 41 bars for ATR(14); NaN before that
    # F - fair value gaps
    fvg_min_size_atr: float = 0.1
    fvg_mitigation_source: str = "wick"  # "wick" (high/low) or "body" (open/close)
    fvg_max_age_bars: int | None = 1000
    # O - order blocks
    ob_zone: str = "candle_to_extreme"  # or "candle"
    ob_min_displacement_atr: float = 1.0
    ob_require_fvg: bool = False
    ob_volume_window: int = 20
    ob_max_age_bars: int | None = 1000
    # L - liquidity
    eq_tolerance_atr: float = 0.1
    eq_lookback_swings: int = 10
    eq_max_bars: int = 300
    sweep_min_excursion_atr: float = 0.1
    liquidity_max_age_bars: int | None = 1000
    # P - premium / discount
    pd_equilibrium_band: float = 0.05  # |position - 50%| <= 5% of the range -> "equilibrium"

    def __post_init__(self) -> None:
        def need(cond: bool, msg: str) -> None:
            if not cond:
                raise ValueError(f"SMCConfig: {msg}")

        need(self.swing_left >= 1 and self.swing_right >= 1, "swing_left/right must be >= 1")
        need(self.break_mode in ("close", "wick"), "break_mode must be 'close' or 'wick'")
        need(self.atr_period >= 1, "atr_period must be >= 1")
        need(0 < self.atr_warmup_tolerance < 1, "atr_warmup_tolerance must be in (0, 1)")
        need(self.fvg_min_size_atr >= 0, "fvg_min_size_atr must be >= 0")
        need(self.fvg_mitigation_source in ("wick", "body"), "fvg_mitigation_source must be 'wick' or 'body'")
        need(self.ob_zone in ("candle", "candle_to_extreme"), "ob_zone must be 'candle' or 'candle_to_extreme'")
        need(self.ob_min_displacement_atr >= 0, "ob_min_displacement_atr must be >= 0")
        need(self.ob_volume_window >= 1, "ob_volume_window must be >= 1")
        need(self.eq_tolerance_atr >= 0, "eq_tolerance_atr must be >= 0")
        need(self.eq_lookback_swings >= 1 and self.eq_max_bars >= 1, "eq lookbacks must be >= 1")
        need(self.sweep_min_excursion_atr >= 0, "sweep_min_excursion_atr must be >= 0")
        need(0 <= self.pd_equilibrium_band < 0.5, "pd_equilibrium_band must be in [0, 0.5)")
        for name in ("fvg_max_age_bars", "ob_max_age_bars", "liquidity_max_age_bars"):
            value = getattr(self, name)
            need(value is None or value >= 1, f"{name} must be None or >= 1")

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def id(self) -> str:
        """Short hash of the engine version + parameters (recorded with every analysis)."""
        blob = json.dumps({"engine": ENGINE_VERSION, **self.to_dict()}, sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()[:12]
