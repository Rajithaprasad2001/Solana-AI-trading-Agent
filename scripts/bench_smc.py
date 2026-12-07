"""SMC engine benchmark: python scripts/bench_smc.py  (best of N wall-clock runs, single thread)."""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_settings  # noqa: E402
from app.data.store import ParquetCandleStore  # noqa: E402
from app.smc import MultiTimeframeSMC, SMCEngine, chart_objects, confluence_report  # noqa: E402
from tests.features.helpers import make_candles, resample  # noqa: E402

SYMBOL = "SOL/USDT"


def timed(fn, repeat=3):
    best, out = float("inf"), None
    for _ in range(repeat):
        t0 = time.perf_counter()
        out = fn()
        best = min(best, time.perf_counter() - t0)
    return best, out


def objects(a) -> int:
    return sum(len(v) for v in a.collections().values())


def main():
    eng = SMCEngine()
    print("synthetic 5m random walk (default config)")
    for n in (100_000, 250_000, 500_000):
        c = make_candles(n, "5m", seed=1)
        t, a = timed(lambda: eng.analyze(c, symbol=SYMBOL, timeframe="5m"), repeat=2)
        print(f"  analyze {n:>7,} candles: {t:6.2f}s  ({n / t / 1e3:6.0f}k candles/s)  objects={objects(a):,}")
    gap = make_candles(500_000, "5m", seed=2).drop(index=range(100_000, 500_000, 5_000)).reset_index(drop=True)
    t, a = timed(lambda: eng.analyze(gap, symbol=SYMBOL, timeframe="5m"), repeat=2)
    print(f"  analyze 500k with 80 gaps ({int(a.bars.seg[-1]) + 1} segments): {t:6.2f}s")

    store = ParquetCandleStore(get_settings().data_cache_dir)
    real = {}
    print("real cached SOL/USDT candles (full cache)")
    for tf in ("5m", "15m", "1h", "4h", "1d"):
        if not store.exists("binance", SYMBOL, tf):
            print(f"  {tf}: not cached")
            continue
        c = store.read("binance", SYMBOL, tf)
        t, a = timed(lambda: eng.analyze(c, symbol=SYMBOL, timeframe=tf))
        real[tf] = (c, a)
        print(f"  {tf:>3}: {len(c):>7,} candles  analyze {t * 1000:7.1f} ms  objects={objects(a):,}")

    if "1h" in real:
        c, a = real["1h"]
        t, view = timed(lambda: a.as_of(a.last_close_ts, include_tentative=True), repeat=20)
        print(f"view as_of (1h full history)              {t * 1000:7.2f} ms")
        t, _ = timed(lambda: view.to_dict(), repeat=5)
        print(f"view to_dict, all {sum(len(v) for v in view.objects.values()):,} objects        {t * 1000:7.1f} ms")
        t, _ = timed(lambda: chart_objects(view, since_ts=view.as_of_ts - 30 * 86_400_000), repeat=5)
        print(f"chart objects (last 30 days)              {t * 1000:7.1f} ms")
        for n in (500, 2000, 5000):
            tail = c.tail(n)
            t, _ = timed(lambda: eng.analyze(tail, symbol=SYMBOL, timeframe="1h").snapshot(), repeat=10)
            print(f"live snapshot from last {n:>5,} 1h candles   {t * 1000:7.1f} ms")

    if all(tf in real for tf in ("1h", "4h", "1d")):
        mtf = MultiTimeframeSMC("1h", {tf: real[tf][1] for tf in ("1h", "4h", "1d")})
        t, frame = timed(lambda: mtf.alignment_frame())
        print(f"MTF alignment frame 1h + 4h + 1d ({len(frame):,} rows)  {t * 1000:7.1f} ms")
        t, views = timed(lambda: mtf.view_at(), repeat=20)
        print(f"MTF view_at (3 timeframes)                {t * 1000:7.2f} ms")
        t, _ = timed(lambda: confluence_report(views["1h"], {k: views[k] for k in ("4h", "1d")}), repeat=20)
        print(f"confluence report                         {t * 1000:7.2f} ms")
    if all(tf in real for tf in ("5m", "15m", "1h", "4h", "1d")):
        mtf = MultiTimeframeSMC("5m", {tf: real[tf][1] for tf in ("5m", "15m", "1h", "4h", "1d")})
        t, frame = timed(lambda: mtf.alignment_frame())
        print(f"MTF alignment frame 5m + 4 HTFs ({len(frame):,} rows)  {t * 1000:7.1f} ms")

    base = make_candles(24 * 365 * 4, "1h", seed=5)
    ctx = {"4h": resample(base, "1h", "4h"), "1d": resample(base, "1h", "1d")}
    t, _ = timed(lambda: MultiTimeframeSMC("1h", {
        "1h": eng.analyze(base, symbol=SYMBOL, timeframe="1h"),
        **{tf: eng.analyze(df, symbol=SYMBOL, timeframe=tf) for tf, df in ctx.items()}}).alignment_frame())
    print(f"synthetic 4 years 1h+4h+1d: analyze all + align  {t:6.2f}s")


if __name__ == "__main__":
    main()
