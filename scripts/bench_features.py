"""Feature pipeline benchmark: python scripts/bench_features.py"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402

from app.features import build_feature_frame, compute_features, load_default_schema  # noqa: E402
from tests.features.helpers import make_candles, resample  # noqa: E402


def timed(fn, repeat=3):
    best = float("inf")
    for _ in range(repeat):
        t0 = time.perf_counter()
        out = fn()
        best = min(best, time.perf_counter() - t0)
    return best, out


def main():
    schema = load_default_schema()
    print(f"schema {schema.id}")
    for n in (100_000, 250_000, 500_000):
        c = make_candles(n, "5m", seed=1)
        t, out = timed(lambda: compute_features(c, "5m", schema))
        print(f"base features   5m x {n:>7,}: {t:6.3f}s  ({n / t / 1e6:.2f} M rows/s)  valid={int(np.isfinite(out.iloc[:, 1:].to_numpy()).all(axis=1).sum()):,}")

    gap = make_candles(500_000, "5m", seed=2).drop(index=range(100_000, 500_000, 5_000)).reset_index(drop=True)
    t, _ = timed(lambda: compute_features(gap, "5m", schema))
    print(f"base features   5m x 500k with 80 gaps (81 segments): {t:6.3f}s")

    base = make_candles(500_000, "1h", seed=3)
    ctx = {"4h": resample(base, "1h", "4h"), "1d": resample(base, "1h", "1d")}
    t, frame = timed(lambda: build_feature_frame(base, schema, ctx))
    print(f"full frame 1h+4h+1d x 500,000 base rows: {t:6.3f}s  shape={frame.shape}  "
          f"memory={frame.memory_usage(deep=True).sum() / 2**20:.0f} MiB")

    tail = base.tail(schema.min_history("1h"))
    tctx = {k: v.tail(schema.min_history(k) + 1) for k, v in ctx.items()}
    t, _ = timed(lambda: build_feature_frame(tail, schema, tctx), repeat=10)
    print(f"live window (min_history={len(tail)} 1h bars): {t * 1000:6.1f} ms")


if __name__ == "__main__":
    main()
