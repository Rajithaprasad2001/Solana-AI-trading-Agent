# Signal decision rules (engine `signals@1.0.0`)

These are the exact rules of `app/signals`. Every threshold lives in
`SignalConfig` (`app/signals/config.py`). The default config id is shown by
`SignalConfig().id`, and every signal records it. Changing a rule requires an
`ENGINE_VERSION` bump and a new regression golden file
(`tests/fixtures/signals_golden_1h_2025q1.json`).

> The defaults are hand-set. None was tuned on trade outcomes, and none has a
> demonstrated edge. One change was made after looking at data: the ML
> threshold (see G4, history note). It was based on the models' probability
> *distribution* and signal frequency, never on returns.

## Conventions

- **Times:** UTC epoch ms. The decision is made at the **close** of base candle
  *t* (`signal_ts` = `as_of_ts` = open + 1h).
- **Inputs at t:**
  - SMC views `as_of(signal_ts)` for 1h, 4h and 1d. HTF candles count only if
    they had closed (`app/smc` M2).
  - The `sol_ta` feature row of candle *t*.
  - The ML probabilities for candle *t*.
- **Evaluation:** both directions (BUY, SELL) are evaluated through G2–G8. A
  direction *passes* if every gate passes.

## G1 Data (no signal at all if it fails)

The decision gets `status = "unavailable"` and `signal = None` when any of the
following holds:

| Code | Condition |
|---|---|
| `missing_market_data` | the decision candle is not the latest closed base candle in the view (or the latest closed candle is not cached, live) |
| `invalid_market_data` | close not a positive finite price |
| `atr_unavailable` | SMC ATR in warm-up (series start or after a gap) |
| `htf_data_missing` | an HTF view's last closed candle is older than the last HTF candle that could have closed by `signal_ts` |
| `features_unavailable` | a required feature is missing or non-finite (warm-up/gap). Required: `ema_spread_20_50, macd_hist_pct, di_spread_14, rsi_14, adx_14, atr_pct_14, volatility_24, volatility_168, bb_width_pct_20` |
| `ml_unavailable` | ML is in use but there is no prediction (the model's 47 features are invalid) |
| `ml_invalid` | the probabilities are not a distribution |
| `ml_schema_mismatch` | the model's feature schema differs from the feature row's |
| `ml_in_sample` | the candle lies inside the model's training period (`training_seen_until_ts` = last training decision + horizon + 1 candle). Allowed only with `ml_allow_in_sample=True` |

## G2 SMC (base timeframe)

The SMC score comes from `app.smc.confluence_report` with the Phase 6 weights,
except that the HTF factor is weighted 0. HTF agreement is a separate gate
(G3), so it is not counted twice. The maximum is 85 points.

| Gate | Rule (BUY; SELL mirrors) | Fail code |
|---|---|---|
| `smc_bias` | net confluence ≥ +20 (`smc_bias_threshold`) | `smc_confluence_insufficient` |
| `smc_trend` | base trend (latest BOS/CHoCH) is bullish (`require_trend_alignment`) | `smc_trend_mismatch` |
| `smc_trigger` | at least one fresh bullish event among `triggers` (see below) | `smc_no_trigger` |
| `smc_location` | price is not in premium (`block_premium_buys`); for SELL, not in discount | `smc_poor_location` |

The `smc_trigger` events are:
- a BOS/CHoCH within 24 candles;
- a sell-side sweep within 24 candles;
- a bullish OB or FVG containing price or within 1 ATR.

## G3 Higher timeframes

| Gate | Rule | Fail code |
|---|---|---|
| `htf_confirmation` | agreeing HTF trends ≥ `htf_min_agree` (1) and opposing ≤ `htf_max_oppose` (0). An undefined HTF trend neither agrees nor opposes | `htf_not_confirmed` |

## G4 ML (research candidate)

**Lean:** `lean(d) = P(d) / (P(BUY) + P(SELL))`. A lean of 0.5 means no
preference. The lean is scale-free, so it ignores how much probability a
class-balanced model puts on HOLD.

| Mode | Gate passes when | Fail code |
|---|---|---|
| `off` | always (ML not used) | |
| `veto` (**default**) | there is no conflict | `ml_smc_conflict` |
| `confirm` | no conflict and `lean(d) ≥ ml_min_lean` (0.55) | `ml_smc_conflict` / `ml_confidence_insufficient` |
| `signal` | no conflict, the model's argmax is *d*, and `P(d) ≥` the model's registered threshold | `ml_smc_conflict` / `ml_confidence_insufficient` |

A **conflict** is `lean(opposite) ≥ ml_conflict_lean` (0.55).

- **Default model:** the registry candidate with the highest *validation*
  balanced accuracy. Ties go to the lower validation log loss, then the earlier
  registration. Currently this is `random_forest-v1-20261207T183933Z`
  (validation balanced accuracy 0.386). Test results and returns are not used.
- **Probabilities** are rounded to 12 decimals. `predict_proba` differs in the
  last bits with batch size and thread order, and rounding makes every candle's
  probabilities identical however they are computed.
- **History note:** the first draft used absolute thresholds, P(d) ≥ 0.40 with
  `confirm` as the default. On real data the class-balanced candidates put
  about 40% on HOLD. P(BUY) had a 90th percentile of 0.34, so the gate passed
  on only 0.1–3.6% of candles and no signal survived. Two changes followed:
  - the gate moved to the scale-free lean;
  - the default mode moved to `veto`, because Phase 5 found no edge, so an
    unvalidated model may block a setup but never create or require one.

## G5 Technical confirmation (feature values, no indicator math)

| Check | BUY | SELL |
|---|---|---|
| `ema_trend` | `ema_spread_20_50 > 0` | `< 0` |
| `macd_momentum` | `macd_hist_pct > 0` | `< 0` |
| `directional_movement` | `di_spread_14 > 0` | `< 0` |
| `rsi_not_extreme` | `rsi_14 ≤ 70` | `rsi_14 ≥ 30` |
| `trend_strength` | `adx_14 ≥ 20` | same |

The gate passes with at least 3 of the 5 checks
(`technical_min_confirmations`). Fail code:
`technical_confirmation_insufficient`.

## G6 Volatility

The regime is set from ATR% (`atr_pct_14`) and the volatility ratio
(`volatility_24 / volatility_168`):

| Regime | Condition |
|---|---|
| `too_quiet` | ATR% < 0.15% |
| `extreme` | ATR% > 5% |
| `shock` | ratio > 2.5 |
| `expanding` | ratio > 1.5 |
| `contracting` | ratio < 0.75 |
| `normal` | otherwise |

The first three regimes block the signal (`volatility_unsuitable`).

## G7 Risk / reward (from SMC structure)

| Gate | Rule (BUY; SELL mirrors) | Fail code |
|---|---|---|
| `stop_loss` | Protective swing = the latest confirmed swing low below the entry reference (last close). Stop = swing − 0.25 ATR. If the stop is closer than 0.5 ATR, it is widened to 0.5 ATR (recorded in `stop_rule`). Invalid if there is no such swing, the stop is farther than 4 ATR, or it is on the wrong side | `invalid_stop_loss` |
| `take_profit` | the nearest active buy-side liquidity above entry (BSL level or EQH pool) | `no_target` |
| `reward_vs_costs` | (target − entry) / entry ≥ 3 × round-trip cost (3 × 0.30% = 0.90%) | `target_too_close` |
| `risk_reward` | net R:R ≥ 1.5, where net R:R = net return at target / net loss at stop, both from `CostModel.long_return` / `short_return` (fee 0.10% and slippage 0.05% per side, the same model as the Phase 5 labels) | `invalid_risk_reward` |

Gross R:R = |target − entry| / |entry − stop| is reported too.

## G8 Confidence (a count of strong evidence families, not an average)

Each family is judged on its own scale against its own threshold:

| Family | Strong when |
|---|---|
| SMC confluence | directional points ≥ 50 |
| technical | 5/5 checks |
| HTF | every HTF agrees |
| risk/reward | net R:R ≥ 2.5 |
| ML lean | lean ≥ 0.65 (`confirm`/`signal` modes only) |

- `score` = strong families / families.
- `level`: `high` if score ≥ 0.75, `medium` if score ≥ 0.40, `low` otherwise.
- The gate requires `level ≥ min_confidence` (default `medium`). Fail code:
  `confidence_below_minimum`.
- Confidence is computed only after G2–G7 pass. It is **not** a probability of
  profit (`calibrated: false`).

## G9 Duplicates and the decision

- If **both** directions pass, the decision is HOLD with
  `conflicting_directions`.
- If **one** direction passes:
  - It is a **duplicate** (HOLD, `duplicate_signal`, with `first_signal_ts`) if
    the same direction with the same setup anchor (the latest BOS/CHoCH id)
    passed on an earlier candle within `dedupe_window_bars` (168).
  - Otherwise it is BUY or SELL.
- If **neither** passes, the decision is HOLD. `reasons` lists every failed
  gate of both directions, and `rejected` holds the per-direction details.

Duplicates are judged on *passes* (before deduplication), not on emitted
signals. The rule is therefore a pure function of the last 168 candles with no
chain of state, and a live decision that replays only the window equals the
full-history decision exactly.

## Signal lifecycle

| Field | Rule |
|---|---|
| `valid_until_ts` | `signal_ts` + 3 candles (`expiry_bars`) |
| `invalidation` | stop touched; a close beyond the protective swing (structure break); expiry; entry drift > 1 ATR; target liquidity taken before entry; an agreeing HTF trend turning |

## Pre-risk validation V1–V8 (`SignalValidator`)

| Check | Rule |
|---|---|
| V1 actionable | BUY/SELL only |
| V2 integrity | content hash unchanged, `executable` false |
| V3 levels | ordered: stop < entry < target for BUY; reversed for SELL; all positive |
| V4 R:R | recomputed gross R:R matches; net R:R ≥ `min_rr` |
| V5 provenance | engine version, config id and schema id present; model id if ML was used |
| V6 timing | `signal_ts ≤ now ≤ valid_until_ts` |
| V7 price | entry drift ≤ 1 ATR, and the stop not already crossed |
| V8 duplicates | setup not already accepted |
