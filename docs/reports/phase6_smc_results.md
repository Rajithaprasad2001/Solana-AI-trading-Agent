# Phase 6 — SMC engine results

Engine `smc@1.0.0`, default `SMCConfig` (id `a252b3470491`), SOL/USDT from the local Binance public-data cache. Generated from the Phase 6 run outputs.

> Descriptive statistics only. Nothing here measures or implies profitability; no SMC rule has been evaluated as a trading strategy.

## 1. Objects detected on real data

| TF | candles | period (UTC, open times) | runtime | swings | BOS | CHoCH | FVG | OB | BSL+SSL | EQH+EQL | sweeps | latest trend / zone |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 5m | 105,120 | 2025-12-07 19:40 → 2026-12-07 19:35 | 1.39 s | 13,129 | 2,449 | 2,541 | 19,754 | 4,012 | 13,129 | 938 | 4,343 | bearish / below_range |
| 15m | 35,040 | 2025-12-07 19:30 → 2026-12-07 19:15 | 0.38 s | 4,469 | 804 | 857 | 5,614 | 1,299 | 4,469 | 317 | 1,546 | bearish / discount |
| 1h | 35,039 | 2022-12-08 18:00 → 2026-12-07 17:00 | 0.43 s | 4,343 | 865 | 783 | 4,983 | 1,284 | 4,343 | 283 | 1,469 | bearish / below_range |
| 4h | 8,760 | 2022-12-08 16:00 → 2026-12-07 12:00 | 0.09 s | 1,114 | 223 | 204 | 1,283 | 320 | 1,114 | 69 | 356 | bearish / premium |
| 1d | 1,720 | 2022-03-23 00:00 → 2026-12-06 00:00 | 0.02 s | 198 | 30 | 42 | 273 | 58 | 198 | 10 | 73 | bearish / below_range |

Final status of zones and levels (counted at the last candle):

| TF | FVG bullish | FVG bearish | OB bullish | OB bearish | BSL | SSL |
|---|---|---|---|---|---|---|
| 5m | active 6, expired 339, fully_mitigated 9,574, partially_mitigated 4 | active 6, expired 447, fully_mitigated 9,375, partially_mitigated 3 | active 3, expired 245, invalidated 1,714 | active 6, expired 311, invalidated 1,729, mitigated 4 | active 13, broken 3,513, expired 518, swept 2,540 | active 8, broken 3,448, expired 418, swept 2,671 |
| 15m | active 6, expired 93, fully_mitigated 2,660, partially_mitigated 1 | active 7, expired 155, fully_mitigated 2,686, partially_mitigated 6 | active 3, expired 81, invalidated 540 | active 5, expired 113, invalidated 554, mitigated 3 | active 16, broken 1,123, expired 197, swept 894 | active 7, broken 1,140, expired 142, swept 950 |
| 1h | active 1, expired 145, fully_mitigated 2,331, partially_mitigated 1 | active 13, expired 120, fully_mitigated 2,365, partially_mitigated 7 | active 1, expired 112, invalidated 512 | active 7, expired 96, invalidated 553, mitigated 3 | active 19, broken 1,119, expired 161, swept 862 | active 3, broken 1,082, expired 188, swept 909 |
| 4h | active 2, expired 38, fully_mitigated 612 | active 12, expired 21, fully_mitigated 594, partially_mitigated 4 | expired 25, invalidated 127 | active 8, expired 17, invalidated 142, mitigated 1 | active 16, broken 323, expired 29, swept 192 | active 1, broken 294, expired 46, swept 213 |
| 1d | expired 13, fully_mitigated 131 | active 6, fully_mitigated 118, partially_mitigated 5 | expired 6, invalidated 24 | active 6, invalidated 21, mitigated 1 | active 10, broken 51, swept 39 | broken 47, expired 7, swept 44 |

## 2. Multi-timeframe alignment (point-in-time, closed HTF candles only)

`trend agreement` = share of base candles (both trends defined) where the HTF trend equals the base trend. `BOS / CHoCH with HTF` = share of base breaks pointing in the HTF trend direction at the break's close.

| base | HTF | HTF state known | trend agreement | HTF bullish / bearish | BOS with HTF trend | CHoCH with HTF trend |
|---|---|---|---|---|---|---|
| 1h (35,039) | 4h | 100.0 % | 64.88 % | 49.5 / 50.28 % | 66.63 % of 863 | 38.62 % of 782 |
| 1h (35,039) | 1d | 100.0 % | 51.97 % | 52.47 / 47.53 % | 50.98 % of 865 | 47.77 % of 783 |
| 15m (35,040) | 1h | 99.99 % | 65.42 % | 47.39 / 52.61 % | 68.62 % of 803 | 39.09 % of 857 |
| 15m (35,040) | 4h | 100.0 % | 52.03 % | 47.22 / 52.78 % | 51.74 % of 804 | 47.26 % of 857 |
| 15m (35,040) | 1d | 100.0 % | 50.18 % | 46.58 / 53.42 % | 49.75 % of 804 | 49.47 % of 857 |
| 5m (105,120) | 15m | 100.0 % | 67.51 % | 48.59 / 51.31 % | 69.23 % of 2,447 | 36.44 % of 2,541 |
| 5m (105,120) | 1h | 99.99 % | 52.85 % | 47.39 / 52.61 % | 52.43 % of 2,449 | 46.22 % of 2,540 |
| 5m (105,120) | 4h | 100.0 % | 49.6 % | 47.22 / 52.78 % | 49.61 % of 2,449 | 49.23 % of 2,541 |
| 5m (105,120) | 1d | 100.0 % | 49.37 % | 46.58 / 53.42 % | 49.61 % of 2,449 | 49.98 % of 2,541 |

Adjacent timeframes (3–4× apart) agree on the trend 65–68 % of the time. Timeframes 12× or more apart agree 49–53 % of the time, which is about what two independent trends would give. 66–69 % of base BOS events point in the adjacent higher timeframe's trend direction, and 61–64 % of CHoCH events point against it, because a CHoCH flips a base trend that usually matched the higher timeframe. These figures describe structure only; they are not a measure of predictive value.

## 3. Non-repainting verification on real data

`python -m app.smc verify --timeframe 5m 15m 1h 4h 1d --cuts 50`: at each sampled cut j (always including the last), **replay** compares `analyse(candles[:j+1]).as_of(T)` with the full analysis as of T, and **perturb** replaces every candle after j with a different random future; the complete serialised view (all objects, statuses, transitions, %, trend, zone, tentative swings) must be identical.

| TF | candles | check | cuts | mismatches | seconds |
|---|---|---|---|---|---|
| 5m | 105,120 | replay | 51 | **0** | 48.05 |
| 5m | 105,120 | perturb_future | 51 | **0** | 104.78 |
| 15m | 35,040 | replay | 51 | **0** | 14.78 |
| 15m | 35,040 | perturb_future | 51 | **0** | 32.93 |
| 1h | 35,039 | replay | 51 | **0** | 15.36 |
| 1h | 35,039 | perturb_future | 51 | **0** | 31.88 |
| 4h | 8,760 | replay | 51 | **0** | 3.61 |
| 4h | 8,760 | perturb_future | 51 | **0** | 6.81 |
| 1d | 1,720 | replay | 51 | **0** | 0.66 |
| 1d | 1,720 | perturb_future | 51 | **0** | 1.32 |

## 4. Example confluence report (analysis only)

`python -m app.smc report --base 1h --htf 4h 1d --as-of 2026-12-07 18:00Z` (last cached 1h close; close 60.05, ATR 1.012).

| factor | weight | bullish | bearish | reason |
|---|---|---|---|---|
| structure | 20 | 0 | 20 | trend is bearish: latest confirmed break is a bearish CHoCH of the swing at 60.33 |
| break | 15 | 0 | 15 | bearish CHoCH confirmed 1 candle(s) ago (close beyond 60.33) |
| fvg | 10 | 0 | 6.0464 | bearish FVG [60.45, 60.83] (0.40 ATR away) |
| order_block | 15 | 0 | 0 | no valid order block contains the price or lies within 1 ATR |
| liquidity_sweep | 15 | 15 | 0 | sell-side liquidity at 60.33 swept 3 candle(s) ago -> bullish |
| premium_discount | 10 | 0 | 0 | price below the dealing range: range no longer contains price |
| htf_alignment | 15 | 0 | 15 | 4h trend bearish; 1d trend bearish |

bullish 15 · bearish 56.0464 · net -41.0464 → context_bias **bearish** (`analysis_only: true`, `orders_created: 0`).

## 5. Benchmarks

`python scripts/bench_smc.py` (Docker, single process, best of N runs):

```
synthetic 5m random walk (default config)
  analyze 100,000 candles:   1.39s  (    72k candles/s)  objects=69,361
  analyze 250,000 candles:   3.54s  (    71k candles/s)  objects=174,506
  analyze 500,000 candles:   7.22s  (    69k candles/s)  objects=348,294
  analyze 500k with 80 gaps (81 segments):   6.91s
real cached SOL/USDT candles (full cache)
   5m: 105,120 candles  analyze  1155.4 ms  objects=73,398
  15m:  35,040 candles  analyze   360.2 ms  objects=23,826
   1h:  35,039 candles  analyze   335.6 ms  objects=22,685
   4h:   8,760 candles  analyze    85.5 ms  objects=5,786
   1d:   1,720 candles  analyze    19.6 ms  objects=1,079
view as_of (1h full history)                 0.78 ms
view to_dict, all 22,685 objects           37.3 ms
chart objects (last 30 days)                 37.7 ms
live snapshot from last   500 1h candles       6.2 ms
live snapshot from last 2,000 1h candles      21.0 ms
live snapshot from last 5,000 1h candles      50.5 ms
MTF alignment frame 1h + 4h + 1d (35,039 rows)     13.0 ms
MTF view_at (3 timeframes)                   1.01 ms
confluence report                            1.47 ms
MTF alignment frame 5m + 4 HTFs (105,120 rows)     46.4 ms
synthetic 4 years 1h+4h+1d: analyze all + align    0.54s
```
