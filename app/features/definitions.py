"""Feature definitions: name -> (group, description, warm-up).

This registry generates the JSON schema (``python -m app.features schema
--write``). At runtime the JSON file is authoritative and the pipeline
checks that what it computes matches it exactly.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.features.warmup import ema_bars, wilder_bars

SCHEMA_NAME = "sol_ta"
SCHEMA_VERSION = "1.0.0"

DEFAULT_PARAMS: dict = {
    "return_periods": [1, 3, 6, 12, 24],
    "momentum_period": 48,
    "ema_spans": [9, 20, 50, 200],
    "ema_spread_pairs": [[9, 20], [20, 50], [50, 200]],
    "rsi_period": 14,
    "macd": {"fast": 12, "slow": 26, "signal": 9},
    "bollinger": {"period": 20, "num_std": 2.0, "ddof": 1},
    "atr_period": 14,
    "adx_period": 14,
    "volatility_windows": [24, 168],
    "range_window": 24,
    "volume_window": 20,
    "convergence_tolerance": 1e-4,
}

DEFAULT_CONTEXT = {
    "timeframes": ["4h", "1d"],
    "features": [
        "ret_1",
        "ret_6",
        "dist_ema_20",
        "dist_ema_50",
        "rsi_14",
        "adx_14",
        "di_spread_14",
        "atr_pct_14",
    ],
    "max_staleness_bars": 1,
}


@dataclass(frozen=True)
class FeatureDef:
    name: str
    group: str
    description: str
    warmup_bars: int


def base_feature_defs(p: dict) -> list[FeatureDef]:
    tol = p["convergence_tolerance"]
    rsi_n, atr_n, adx_n = p["rsi_period"], p["atr_period"], p["adx_period"]
    m = p["macd"]
    bb = p["bollinger"]
    vw = p["volume_window"]
    out: list[FeatureDef] = []

    for n in p["return_periods"]:
        out.append(FeatureDef(f"ret_{n}", "returns", f"close / close[{n} bars ago] - 1", n))
    k = p["momentum_period"]
    out.append(FeatureDef(f"mom_{k}", "momentum", f"close / close[{k} bars ago] - 1 (longer-horizon momentum)", k))

    for s in p["ema_spans"]:
        out.append(FeatureDef(f"dist_ema_{s}", "trend", f"close / EMA{s} - 1", ema_bars(s, tol)))
    for a, b in p["ema_spread_pairs"]:
        out.append(FeatureDef(f"ema_spread_{a}_{b}", "trend", f"EMA{a} / EMA{b} - 1",
                              max(ema_bars(a, tol), ema_bars(b, tol))))

    out.append(FeatureDef(f"rsi_{rsi_n}", "momentum", f"Wilder RSI({rsi_n}), 0-100", 1 + wilder_bars(rsi_n, tol)))

    macd_bars = max(ema_bars(m["fast"], tol), ema_bars(m["slow"], tol))
    sig_bars = macd_bars + ema_bars(m["signal"], tol)
    out += [
        FeatureDef("macd_pct", "momentum", f"MACD({m['fast']},{m['slow']}) / close", macd_bars),
        FeatureDef("macd_signal_pct", "momentum", f"MACD signal({m['signal']}) / close", sig_bars),
        FeatureDef("macd_hist_pct", "momentum", "(MACD - signal) / close", sig_bars),
    ]

    bw = bb["period"] - 1
    out += [
        FeatureDef(f"bb_width_pct_{bb['period']}", "volatility",
                   f"(upper - lower) / middle, BB({bb['period']},{bb['num_std']})", bw),
        FeatureDef(f"bb_pos_{bb['period']}", "volatility", "(close - lower) / (upper - lower)", bw),
    ]

    out.append(FeatureDef(f"atr_pct_{atr_n}", "volatility", f"Wilder ATR({atr_n}) / close", 1 + wilder_bars(atr_n, tol)))

    adx_di = 1 + wilder_bars(adx_n, tol)
    out += [
        FeatureDef(f"adx_{adx_n}", "trend", f"Wilder ADX({adx_n}), 0-100", adx_di + wilder_bars(adx_n, tol)),
        FeatureDef(f"plus_di_{adx_n}", "trend", f"+DI({adx_n}), 0-100", adx_di),
        FeatureDef(f"minus_di_{adx_n}", "trend", f"-DI({adx_n}), 0-100", adx_di),
        FeatureDef(f"di_spread_{adx_n}", "trend", "+DI - -DI", adx_di),
    ]

    for w in p["volatility_windows"]:
        out.append(FeatureDef(f"volatility_{w}", "volatility", f"std of 1-bar returns over {w} bars", w))

    rw = p["range_window"]
    out += [
        FeatureDef(f"range_pos_{rw}", "price_action", f"(close - min low{rw}) / (max high{rw} - min low{rw})", rw - 1),
        FeatureDef("hl_range_pct", "price_action", "(high - low) / close", 0),
        FeatureDef("body_pct", "price_action", "(close - open) / open", 0),
        FeatureDef(f"volume_ratio_{vw}", "volume", f"volume / SMA{vw}(volume)", vw - 1),
        FeatureDef(f"volume_z_{vw}", "volume", f"(volume - SMA{vw}) / std{vw}", vw - 1),
    ]
    return out


def context_column(timeframe: str, feature: str) -> str:
    return f"{timeframe}__{feature}"
