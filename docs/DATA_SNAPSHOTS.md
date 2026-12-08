# Reproducible data snapshots (Phase 7, part A)

A **data snapshot** fixes exactly which cached candles a historical experiment
may use. You can then repeat the experiment later and get the same numbers, even
after the live cache has grown. Code: `app/data/snapshot.py`.

## 1. Boundary rule

For one symbol, a candle on timeframe `tf` is in the snapshot if and only if:

```
start_ms[tf] <= open_time     and     open_time + tf <= end_ms
```

- **`end_ms`** is a *close-time* bound (UTC epoch ms). A candle belongs to the
  snapshot only if it had closed by `end_ms`. For example, with
  `end = 2026-12-07T18:00Z`:
  - the 4h candle opened at 16:00 is excluded, because it was still forming;
  - the 1d candle of 2026-12-07 is excluded too.
- **`start_ms`** is pinned *per timeframe* when the snapshot is created. It is
  the first cached candle at or after the requested start. A later backfill of
  older history therefore cannot change the dataset.
- **Explicit UTC only.** `--end` / `--start` accept `2026-12-07T18:00:00Z`,
  `...+00:00` or epoch milliseconds. Naive strings, date-only strings and
  non-UTC offsets are rejected. A boundary must never depend on the machine's
  time zone.

## 2. Fingerprints and manifest

- Each timeframe gets a sha256 over the canonical candle bytes. The bytes are
  sorted unique `timestamp` (int64) followed by `open, high, low, close, volume`
  (float64), all little-endian.
- The snapshot fingerprint covers symbol, source, `end_ms`, the boundary rule,
  and every timeframe's `start_ms`, row count and sha256.
- The manifest (`data/snapshots/<name>.json`, committed) stores the following.
  Loading a manifest re-checks that its fingerprint matches its contents.

| Field | Content |
|---|---|
| `snapshot_id` | `SOLUSDT-<end>-<fingerprint[:12]>` |
| `end_ms`, `end` | the close-time bound, also as ISO-8601 |
| per timeframe | `start`, `rows`, first/last open and close, `gaps`, `missing_candles`, `sha256` |
| `boundary_rule`, `created_at`, `notes` | |

## 3. Guarantees

Creating a snapshot is refused in two cases, because in both later candles
would change the dataset:
- `end_ms` is in the future;
- a timeframe's cache does not yet reach `end_ms` (update the cache first).

`SnapshotMarketData(data, snapshot)` is a read-only view with the
`MarketDataService` read API:
- It **verifies every fingerprint** first. Revised, removed or inserted candles
  inside the boundary raise `SnapshotMismatchError`.
- `get_candles` serves snapshot candles only, so future data cannot leak in.
- `source.now_ms()` returns `end_ms`. Every "latest closed candle" computation
  (FeatureService, SMCService, SignalService) sees the market as it was at
  `end_ms`.
- `update` / `backfill` / `refresh=True` raise `SnapshotReadOnlyError`, so
  nothing is downloaded during a historical run.

## 4. ML experiments

```bash
python -m app.data snapshot --end 2026-12-07T18:00:00Z --timeframe 1h 4h 1d --name phase5_ml --write
python -m app.data verify-snapshot --manifest data/snapshots/phase5_ml.json
python -m app.ml dataset   --snapshot data/snapshots/phase5_ml.json     # dataset fingerprint only
python -m app.ml run       --end 2026-12-07T18:00:00Z                   # pinned run (new folder)
python -m app.ml reproduce --reference docs/reports/phase5_ml_results.json --snapshot data/snapshots/phase5_ml.json
```

- **Every run is pinned.** Without `--end`, the bound is the close of the
  latest cached 1h candle. The manifest is stored in the results
  (`data_snapshot`) and as `snapshot.json` in the run folder.
- **Outputs never overwrite.**
  - Each run writes a new folder `models/registry/experiments/<run_id>/`
    containing `results.json`, `report.md`, `snapshot.json` and the equity
    files.
  - `--publish NAME` copies the results to `docs/reports/NAME_*` and refuses
    if those files exist. The Phase 5 report files are therefore protected.
  - `--no-register` keeps a run out of the model registry.
- **`reproduce` checks a stored run.** It works in three steps:
  1. It rebuilds the dataset and checks its fingerprint (this fails fast).
  2. It re-runs the experiment with the registry disabled.
  3. It compares every number with the stored results.

  Only these keys are ignored: `run_id`, `runtime_seconds`,
  `post_run_additions`, `data_snapshot`, `reproduction`, `models.*.registry`.
  It writes `reproduction.json` in the run folder and exits with 1 on any
  difference.

## 5. Phase 5 is pinned

`data/snapshots/phase5_ml.json` has `end = 2026-12-07T18:00:00Z` and
fingerprint `00044c0789da…`:

| TF | Rows | Range (open times) |
|---|---|---|
| 1h | 35,039 | 2022-12-08 18:00 → 2026-12-07 17:00 |
| 4h | 8,760 | 2022-12-08 16:00 → 2026-12-07 12:00 |
| 1d | 1,720 | 2022-03-23 → 2026-12-06 |

The cache was last written at 2026-12-07 18:22 UTC, before the Phase 5 run at
18:38, so the manifest describes exactly the data that run used. This was
verified in Phase 7:

- The rebuilt dataset fingerprint equals the recorded one,
  `38bd3b831ce6e85eb2554a6d9d073109aec7f0b768e5f35310b8df29e0a7a6e9`.
- `reproduce` re-ran the full experiment and found **0 differences** in every
  stored number (exact comparison).
- The 1h/4h/1d cache was then updated (+11 / +3 / +1 candles, 0 revised). The
  snapshot still verifies and the dataset fingerprint is unchanged. An unpinned
  dataset now gives a different fingerprint (`8d6af6ed…`), which shows why
  experiments must be pinned.
