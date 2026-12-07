# Feature Schema: `sol_ta` v1.0.0

- **File:** `app/features/schemas/ta_v1.json` (authoritative)
- **Schema id:** `sol_ta@1.0.0#3eaf836965d6`. The suffix is the first 12 characters of the SHA-256 of the canonical JSON. Every trained model must store this id, and inference refuses any other.
- **Code:**
  - `app/features/indicators.py` holds the only copy of the indicator math.
  - `definitions.py` holds the names and warm-ups.
  - `pipeline.py` computes the features.
  - `multitimeframe.py` aligns context timeframes.
  - `service.py` connects the pipeline to the market data service.

## Contract

| Rule | How it is enforced |
|---|---|
| Same calculations everywhere | Training, backtest, live and paper trading all call `build_feature_frame`. A test fails if `.ewm(`, `.rolling(` or `pct_change(` appear outside `app/features/indicators.py` (except in `legacy/` and `tests/`). |
| Exact names and order | `FeatureSchema.validate_columns` runs on every frame, training matrix and inference row. |
| Schema cannot drift from code | `FeatureSchema.load` regenerates the schema from the file's own params and refuses any difference. |
| Scale-free | No raw price or volume columns. A test checks that multiplying prices by 1000 and volume by 1e6 leaves every feature unchanged (within 1e-9). |
| No silent zero-fill | Undefined values (warm-up, 0/0, missing context) stay NaN. `training_matrix` drops such rows and logs the count. `inference_row` raises and names the bad features. |
| No look-ahead | Every indicator is causal. Context candles are used only after they close. See *Look-ahead guarantees*. |

## Regenerating after a change

1. Edit `DEFAULT_PARAMS` / `DEFAULT_CONTEXT` in `app/features/definitions.py`.
2. Bump `SCHEMA_VERSION`. A changed definition is a new schema.
3. Run `docker compose run --rm dev python -m app.features schema --write`.
4. Retrain the models. Old models keep their old schema id and are rejected against the new one.

## Parameters (v1.0.0)

```json
"return_periods": [1, 3, 6, 12, 24], "momentum_period": 48,
"ema_spans": [9, 20, 50, 200], "ema_spread_pairs": [[9,20],[20,50],[50,200]],
"rsi_period": 14, "macd": {"fast": 12, "slow": 26, "signal": 9},
"bollinger": {"period": 20, "num_std": 2.0, "ddof": 1},
"atr_period": 14, "adx_period": 14, "volatility_windows": [24, 168],
"range_window": 24, "volume_window": 20, "convergence_tolerance": 1e-4,
"context": {"timeframes": ["4h", "1d"], "max_staleness_bars": 1, "features": [8 listed below]}
```

## Data requirements

- **Input:** `timestamp` (candle open time, UTC ms, on the timeframe grid), `open, high, low, close` in USDT, and `volume` in SOL. Closed candles only. Input is validated by `app.data.validation`, and invalid candles raise an error.
- **Minimum history** for a fully valid latest row:
  - **1h: 923 bars**, the EMA-200 warm-up
  - **4h: 252 bars**
  - **1d: 252 bars**, the ADX warm-up
- **Gaps:** indicators restart after a missing candle, and the rows inside the new warm-up are NaN. No value bridges a gap.

### Warm-up rule

For a rolling window `w`, the first `w - 1` bars are invalid, plus any warm-up of its input. EMA and Wilder smoothers are seeded with the first value (`adjust=False`). The seed's weight after `k` bars is `(1 - alpha)^k`, and a value counts as converged once that weight is below `1e-4`. That gives:
- EMA-200: 922 bars
- Wilder-14: 125 bars
- ADX: 1 + 125 + 125 = 251 bars

Because of this rule, recomputing only `min_history` bars (what the live system does) reproduces the full-history value within about 2e-4 for fraction-valued features and about 2e-2 for 0–100 oscillators. Tests check this.

## Look-ahead guarantees (tested in `tests/features/test_lookahead.py`)

1. **Prefix invariance:** features computed on `candles[:k]` exactly equal the first `k` rows computed on the full history, for several values of `k`.
2. **Future perturbation:** shocking every candle after `t` (prices ±5%, volume ×3) leaves rows `< t` bit-identical.
3. **Single-row replay:** row `i` computed from `candles[:i+1]` alone equals the full computation.
4. **Spike isolation:** a volume or price spike at `t` changes nothing before `t`.
5. **Context timing:** a 4h candle opened at `T` first appears on the 1h row that closes at `T + 4h`.
6. **Context is latest-closed only:** every aligned context candle satisfies `T + step_ctx ≤ t + step_base < T + 2·step_ctx`.
7. **Future context supplied but unused:** a truncated base series combined with the full context history gives the same result as the full frame.
8. **Context perturbation:** changing one 4h candle changes only rows that close at or after that candle's close.
9. **Missing context gives NaN:** a missing 4h candle produces NaN context, never a stale value.
10. **Live window equals history:** see *Warm-up rule*.

These tests were themselves checked by mutation testing. Four deliberately injected leaks were each caught: a next-bar return, centered rolling windows, a 4h candle used at its open, and an EMA fed the next close.

## Feature list (47)
| # | Feature | Group | TF | Warm-up bars | Definition |
|---|---|---|---|---|---|
| 1 | `ret_1` | returns | 1h | 1 | close / close[1 bars ago] - 1 |
| 2 | `ret_3` | returns | 1h | 3 | close / close[3 bars ago] - 1 |
| 3 | `ret_6` | returns | 1h | 6 | close / close[6 bars ago] - 1 |
| 4 | `ret_12` | returns | 1h | 12 | close / close[12 bars ago] - 1 |
| 5 | `ret_24` | returns | 1h | 24 | close / close[24 bars ago] - 1 |
| 6 | `mom_48` | momentum | 1h | 48 | close / close[48 bars ago] - 1 (longer-horizon momentum) |
| 7 | `dist_ema_9` | trend | 1h | 42 | close / EMA9 - 1 |
| 8 | `dist_ema_20` | trend | 1h | 93 | close / EMA20 - 1 |
| 9 | `dist_ema_50` | trend | 1h | 231 | close / EMA50 - 1 |
| 10 | `dist_ema_200` | trend | 1h | 922 | close / EMA200 - 1 |
| 11 | `ema_spread_9_20` | trend | 1h | 93 | EMA9 / EMA20 - 1 |
| 12 | `ema_spread_20_50` | trend | 1h | 231 | EMA20 / EMA50 - 1 |
| 13 | `ema_spread_50_200` | trend | 1h | 922 | EMA50 / EMA200 - 1 |
| 14 | `rsi_14` | momentum | 1h | 126 | Wilder RSI(14), 0-100 |
| 15 | `macd_pct` | momentum | 1h | 120 | MACD(12,26) / close |
| 16 | `macd_signal_pct` | momentum | 1h | 162 | MACD signal(9) / close |
| 17 | `macd_hist_pct` | momentum | 1h | 162 | (MACD - signal) / close |
| 18 | `bb_width_pct_20` | volatility | 1h | 19 | (upper - lower) / middle, BB(20,2.0) |
| 19 | `bb_pos_20` | volatility | 1h | 19 | (close - lower) / (upper - lower) |
| 20 | `atr_pct_14` | volatility | 1h | 126 | Wilder ATR(14) / close |
| 21 | `adx_14` | trend | 1h | 251 | Wilder ADX(14), 0-100 |
| 22 | `plus_di_14` | trend | 1h | 126 | +DI(14), 0-100 |
| 23 | `minus_di_14` | trend | 1h | 126 | -DI(14), 0-100 |
| 24 | `di_spread_14` | trend | 1h | 126 | +DI - -DI |
| 25 | `volatility_24` | volatility | 1h | 24 | std of 1-bar returns over 24 bars |
| 26 | `volatility_168` | volatility | 1h | 168 | std of 1-bar returns over 168 bars |
| 27 | `range_pos_24` | price_action | 1h | 23 | (close - min low24) / (max high24 - min low24) |
| 28 | `hl_range_pct` | price_action | 1h | 0 | (high - low) / close |
| 29 | `body_pct` | price_action | 1h | 0 | (close - open) / open |
| 30 | `volume_ratio_20` | volume | 1h | 19 | volume / SMA20(volume) |
| 31 | `volume_z_20` | volume | 1h | 19 | (volume - SMA20) / std20 |
| 32 | `4h__ret_1` | context_returns | 4h | 1 | [4h, last CLOSED 4h candle] close / close[1 bars ago] - 1 |
| 33 | `4h__ret_6` | context_returns | 4h | 6 | [4h, last CLOSED 4h candle] close / close[6 bars ago] - 1 |
| 34 | `4h__dist_ema_20` | context_trend | 4h | 93 | [4h, last CLOSED 4h candle] close / EMA20 - 1 |
| 35 | `4h__dist_ema_50` | context_trend | 4h | 231 | [4h, last CLOSED 4h candle] close / EMA50 - 1 |
| 36 | `4h__rsi_14` | context_momentum | 4h | 126 | [4h, last CLOSED 4h candle] Wilder RSI(14), 0-100 |
| 37 | `4h__adx_14` | context_trend | 4h | 251 | [4h, last CLOSED 4h candle] Wilder ADX(14), 0-100 |
| 38 | `4h__di_spread_14` | context_trend | 4h | 126 | [4h, last CLOSED 4h candle] +DI - -DI |
| 39 | `4h__atr_pct_14` | context_volatility | 4h | 126 | [4h, last CLOSED 4h candle] Wilder ATR(14) / close |
| 40 | `1d__ret_1` | context_returns | 1d | 1 | [1d, last CLOSED 1d candle] close / close[1 bars ago] - 1 |
| 41 | `1d__ret_6` | context_returns | 1d | 6 | [1d, last CLOSED 1d candle] close / close[6 bars ago] - 1 |
| 42 | `1d__dist_ema_20` | context_trend | 1d | 93 | [1d, last CLOSED 1d candle] close / EMA20 - 1 |
| 43 | `1d__dist_ema_50` | context_trend | 1d | 231 | [1d, last CLOSED 1d candle] close / EMA50 - 1 |
| 44 | `1d__rsi_14` | context_momentum | 1d | 126 | [1d, last CLOSED 1d candle] Wilder RSI(14), 0-100 |
| 45 | `1d__adx_14` | context_trend | 1d | 251 | [1d, last CLOSED 1d candle] Wilder ADX(14), 0-100 |
| 46 | `1d__di_spread_14` | context_trend | 1d | 126 | [1d, last CLOSED 1d candle] +DI - -DI |
| 47 | `1d__atr_pct_14` | context_volatility | 1d | 126 | [1d, last CLOSED 1d candle] Wilder ATR(14) / close |

## Legacy feature set (v0)

`app/features/legacy.py` reproduces the 27-feature input of the existing `ai/sol_model.joblib`, including its raw-price columns, using the central indicators. A fixture test checks it is identical to the old `create_features` (rtol 1e-13). It exists only until Phase 5 replaces that model, and new models must use `sol_ta`.
