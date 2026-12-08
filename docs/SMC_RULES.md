# SMC detection rules — specification

Engine `smc@1.0.0` (`app/smc/`). This file is the specification. Each rule ID
(S1, B2, …) also appears in the module that implements it. If a rule changes,
change the code, this file, `ENGINE_VERSION` and the golden regression file
together.

For an overview, the output formats and usage, see [SMC.md](SMC.md).

**Analysis only.** None of these rules has been tested for profitability. The
engine creates no orders and no BUY/SELL signals.

## 0. Conventions

| Term | Meaning |
|---|---|
| candle `i` | the i-th **closed** candle of one symbol and timeframe, from `MarketDataService` |
| `ts[i]` | candle OPEN time, UTC epoch ms |
| close time of `i` | `ts[i] + timeframe`: the first moment the candle's values are known |
| `detection_ts` | OPEN time of the candle an object is anchored to |
| `confirmation_ts` | CLOSE time of the candle whose close made the object known. An object is never visible before it |
| transition | later status change, stamped with the CLOSE time of the candle that caused it |
| segment | run of consecutive candles with no missing candle. A missing candle starts a new segment |
| ATR | Wilder ATR(14) from `app.features.indicators.atr`, computed per segment. It is NaN for the first 41 candles of each segment (`app.features.warmup.wilder_bars(14, 0.05)`) |
| volume ratio | `app.features.indicators.volume_ratio(volume, 20)`, computed per segment |

**Gaps.** A pattern that needs consecutive candles is never built across a
missing candle: pivot windows (S2), the three FVG candles (F1) and an order
block leg (O1). Levels that already exist, such as swings, liquidity levels and
the dealing range, stay valid across a gap.

**Point-in-time.** The state at time `t` is built only from objects with
`confirmation_ts <= t` and transitions with `ts <= t`. Therefore it depends only
on candles closed by `t`.

## S — Swings (`swings.py`)

| ID | Rule |
|---|---|
| S1 | **Swing high** at candle `i`: `high[i] >` every high of the `swing_left` candles before it, **and** `high[i] >=` every high of the `swing_right` candles after it. **Swing low** is the mirror rule using lows (`<` on the left, `<=` on the right). When candles tie, the left-most one wins. |
| S2 | Candles `i − left … i + right` must all be in one segment. |
| S3 | A swing is confirmed at the close of candle `i + swing_right`, a delay of `swing_right` candles (default 5). It does not exist before that. |
| S4 | Each swing is labelled against the previous swing of the same kind: **HH** if a high is above the previous high, otherwise **LH**; **LL** if a low is below the previous low, otherwise **HL**. HH and HL are bullish; LH and LL are bearish. The first swing of each kind has no label and is neutral. |
| S5 | **Tentative swings** are candidates among the last `swing_right` candles that may still become swings. They appear only in snapshots, with status `unconfirmed` and a `confirmable_at` time. No other rule ever uses them. |

## B — Break of structure / change of character (`structure.py`)

| ID | Rule |
|---|---|
| B1 | The references are the most recently **confirmed** swing high (bullish reference) and swing low (bearish reference). When a newer swing of the same kind is confirmed, it replaces the reference, whether or not the old one was broken. |
| B2 | At each candle close, the engine checks only references confirmed at an **earlier** close. A swing cannot be broken by the candle that confirms it. |
| B3 | **Bullish break:** `close > reference high`. **Bearish break:** `close < reference low`. With `break_mode="wick"`, high and low are used instead of close. Each swing can be broken only once. |
| B4 | A break against the current trend is a **CHoCH**. A break in the trend's direction is a **BOS**, and so is the first break in the data, when no trend exists yet (`first_break=true`). After each break, the trend becomes the break's direction. |
| B5 | A break is confirmed at the close of the break candle (delay 0). `price_level` is the swing price, and `break_price` is the close (or wick) that broke it. If a bullish and a bearish break happen on the same candle, the bullish one is processed first. |

## F — Fair value gaps (`fvg.py`)

The three candles are `a = c−2`, `b = c−1` and `c`, all in one segment.

| ID | Rule |
|---|---|
| F1 | **Bullish FVG:** `low[c] > high[a]` and `close[b] > high[a]`; zone `[high[a], low[c]]`. **Bearish FVG:** `high[c] < low[a]` and `close[b] < low[a]`; zone `[high[c], low[a]]`. |
| F2 | Size filter: `upper − lower >= fvg_min_size_atr × ATR[c]` (default 0.1). While ATR is in warm-up, no FVG is reported unless the filter is set to 0. |
| F3 | Confirmed at the close of `c`. The anchor is `b`, so the delay is 1 candle. |
| F4 | **Mitigation %** = deepest penetration into the zone since confirmation ÷ zone height. It is measured with wicks by default, or with candle bodies (`fvg_mitigation_source="body"`). Between 0 and 100 % the status is `partially_mitigated`, and the % is recorded each time it reaches a new maximum. At 100 % the status is `fully_mitigated`: the gap is terminal and no longer valid. |
| F5 | A gap still alive after `fvg_max_age_bars` candles (default 1000) becomes `expired` (terminal). |

## O — Order blocks (`order_blocks.py`)

An order block exists **only** where a BOS or CHoCH happened. An
opposite-coloured candle anywhere else is never an order block. The rules below
describe a bullish break at candle `k` of the swing high at candle `p`. The
bearish rules mirror them.

| ID | Rule |
|---|---|
| O1 | The leg `p+1 … k` must be one segment. |
| O2 | `m` = the **last** candle with the lowest low in `p+1 … k`, which is where the move started. |
| O3 | The OB candle `j` = the **last bearish candle** (`close < open`) in `p+1 … m`. If there is none, no order block is created. |
| O4 | Zone `candle_to_extreme` (default): `[low[m], high[j]]`. Zone `candle`: `[low[j], high[j]]`. |
| O5 | Displacement `(close[k] − upper) / ATR[k]` must be `>= ob_min_displacement_atr` (default 1.0). If ATR is unknown, no order block is created unless the filter is 0. Optionally (`ob_require_fvg`), a same-direction FVG must also be confirmed within `j+2 … k`. |
| O6 | Confirmed at the close of the break candle `k`, a delay of `k − j` candles. Until the break closes, the engine does not know whether the candle is an order block. |
| O7 | The lifecycle starts at candle `k+1`. Any trade into the zone makes it `mitigated`, with the depth % recorded at each new maximum, and it stays valid. A **close** beyond the far side makes it `invalidated` (terminal). If it is still alive after `ob_max_age_bars` candles, it becomes `expired`. |

**Strength** is a number from 0 to 100. It is a descriptive score, not a
probability, and has not been validated. It is 100 × the weighted sum of these
components, all stored in `meta.strength_components`:

| Component | Value | Weight |
|---|---|---|
| displacement | `min(displacement / 3, 1)` | 0.4 |
| fvg | 1 if a same-direction FVG was confirmed within `j+2 … k`, otherwise 0 | 0.2 |
| volume | `min(volume_ratio[k] / 2, 1)` | 0.2 |
| liquidity_sweep | 1 if a same-direction sweep was confirmed within `j … k`, otherwise 0 | 0.2 |

## L — Liquidity (`liquidity.py`)

| ID | Rule |
|---|---|
| L1 | Every confirmed swing high is a **buy-side liquidity level (BSL)**, and every confirmed swing low is a **sell-side level (SSL)**. A level is created when its swing is confirmed. |
| L2 | **Equal highs (EQH).** When swing high `s_j` is confirmed, the engine looks for the most recent earlier swing high `s_i` that meets all of these conditions: it is within `eq_lookback_swings` swings (10) and `eq_max_bars` candles (300); <code>&#124;P_i − P_j&#124; <= eq_tolerance_atr × ATR</code> at the confirmation of `s_j` (0.1); and no high between the two pivots exceeds `max(P_i, P_j)`. If one is found, they form a pool at `max(P_i, P_j)`. If `s_i` is already the last member of a pool that is still active, that pool is extended instead: a new pool with one more member replaces it, and the old one becomes `superseded`. **Equal lows (EQL)** follow the mirror rule with `min` and lows. |
| L3 | After creation, the **first candle that trades beyond a level decides** what happens to it. For buy-side levels (sell-side mirrors this): if `close > level`, the level is **broken** (a confirmed breakout); otherwise, if `high > level + sweep_min_excursion_atr × ATR` (0.1), it is **swept** (wick through, close back inside). A poke smaller than the excursion, with the close back inside, is ignored. |
| L4 | A sweep of buy-side liquidity is a **bearish sweep**, and a sweep of sell-side liquidity is a **bullish sweep**. All levels and pools swept by one candle form a single sweep event, confirmed at that candle's close (delay 0). |
| L5 | Levels and pools still active after `liquidity_max_age_bars` candles (1000) become `expired`. |
| L6 | While ATR is in warm-up, no pools are formed and the sweep excursion is 0. |

A level's status records only that **first** event. If price later closes
beyond a level that was already swept, the close appears as a BOS/CHoCH in the
structure (B3), which tracks the same swing separately, not as a new
liquidity-level status. A report can therefore show "swept 3 candles ago" and
"CHoCH 1 candle ago" at the same price: a sweep that failed and was followed by
a real break.

With the default settings, the sweep excursion (0.1 ATR) equals the
equal-highs tolerance (0.1 ATR). So a second high within the tolerance normally
does not count as a sweep of the first one. The two thresholds use ATR at
different candles, however. A second high right at the edge of the tolerance
can therefore still register as a sweep of the earlier level; the pool is formed
either way.

## P — Premium / discount (`premium_discount.py`)

| ID | Rule |
|---|---|
| P1 | The dealing range is defined by the latest **confirmed** swing high and the latest **confirmed** swing low. It is updated whenever a new swing is confirmed; several swings confirmed on one candle give one update. The previous range becomes `superseded`. |
| P2 | Equilibrium = `(high + low) / 2`. The premium zone is `[equilibrium, high]`, and the discount zone is `[low, equilibrium]`. |
| P3 | If the swing low is not below the swing high, the range is invalid (`meta.valid=false`) and the zone is `undefined`. |
| P4 | Position = `(price − low) / (high − low)`. The price is classified as follows: above 100 % → `above_range`; below 0 % → `below_range`; <code>&#124;position − 50 %&#124; <= pd_equilibrium_band</code> (5 %) → `equilibrium`; otherwise above 50 % → `premium`, and below 50 % → `discount`. |

## M — Multi-timeframe (`mtf.py`)

| ID | Rule |
|---|---|
| M1 | Each timeframe is analysed on its own closed candles by the same engine. Timeframes are never merged before detection. |
| M2 | At time `t`, a timeframe contributes only objects with `confirmation_ts <= t`, and its state after the last candle **closed** by `t`. A higher-timeframe (HTF) candle that is still open at `t` (`T + htf > t`) is never used. |
| M3 | Per-candle alignment onto the base timeframe reuses `app.features.multitimeframe.align_context`. The base candle opened at `t` (decided at its close, `t + base`) may use the HTF candle `T` only if `T + htf <= t + base`. If an HTF candle is missing, the result is unknown (NaN), never a stale value. |
| M4 | Supported timeframes: 5m, 15m, 1h, 4h and 1d (`"1D"` is accepted). Every context timeframe must be strictly higher than the base timeframe. |

`view_at` (object filtering) and `alignment_frame` (`align_context`) implement
M2 and M3 independently. A test checks that the two give the same higher-timeframe
state.

## C — Confluence report (`confluence.py`)

The report describes the context. It does not create BUY/SELL signals or
orders. Each factor gives bullish and bearish points, from 0 up to its weight,
together with a reason and the evidence it used. The weights are not optimised.

| ID | Factor | Weight | Bullish / bearish points |
|---|---|---|---|
| C1 | structure | 20 | the direction of the latest confirmed BOS/CHoCH (the trend) |
| C2 | break | 15 | a BOS/CHoCH confirmed within the last `recent_bars` (24) base candles |
| C3 | fvg | 10 | the nearest valid FVG of each direction that contains the price or lies within `proximity_atr` (1.0) × ATR: weight × (1 − distance / (proximity × ATR)). Bullish FVGs count as bullish, bearish FVGs as bearish |
| C4 | order_block | 15 | the same as C3, applied to valid order blocks |
| C5 | liquidity_sweep | 15 | a sweep within the last `recent_bars` candles: a sell-side sweep counts as bullish, a buy-side sweep as bearish |
| C6 | premium_discount | 10 | discount counts as bullish and premium as bearish; equilibrium, outside the range or no range gives 0 |
| C7 | htf_alignment | 15 | each higher timeframe adds weight ÷ (number of HTFs) to the direction of its trend |
| C8 | scores | — | `bullish_score` and `bearish_score` are the sums of the points (0–100 each); `net = bullish − bearish` |
| C9 | context_bias | — | `bullish` if net ≥ 20, `bearish` if net ≤ −20, otherwise `neutral`. This describes the context; it is not an instruction |

## Confirmation delays

| Object | Anchor (`detection_ts`) | Confirmed at the close of | Delay (candles) |
|---|---|---|---|
| swing high / low | pivot candle `i` | `i + swing_right` | `swing_right` (5) |
| BOS / CHoCH | break candle `k` | `k` | 0 |
| FVG | middle candle `b` | `c = b + 1` | 1 |
| order block | OB candle `j` | break candle `k` | `k − j` (≥ 1) |
| liquidity level (BSL/SSL) | swing candle | the swing's confirmation | `swing_right` |
| EQH / EQL pool | first member's pivot | confirmation of the newest member | ≥ `swing_right` |
| liquidity sweep | sweep candle | the same candle | 0 |
| dealing range | the newer of its two swings | that swing's confirmation | ≥ `swing_right` |
| higher-timeframe state | HTF candle `T` | `T + htf` | one full HTF candle |

Every object stores its delay in `meta.confirmation_delay_bars`.

## Lifecycles

| Type | Statuses (→ marks a transition; **bold** = terminal) |
|---|---|
| fvg | `active` → `partially_mitigated` (the % grows) → **`fully_mitigated`** or **`expired`** |
| order_block | `active` → `mitigated` (the % grows) → **`invalidated`** or **`expired`** |
| liquidity_level | `active` → **`swept`**, **`broken`** or **`expired`** |
| liquidity_pool | `active` → **`swept`**, **`broken`**, **`expired`** or **`superseded`** (extended by a new member) |
| dealing_range | `active` → **`superseded`** |
| swing, bos, choch, liquidity_sweep | `confirmed` (never changes) |

A zone or level counts as valid when its status is `active`,
`partially_mitigated` (FVG) or `mitigated` (OB).
