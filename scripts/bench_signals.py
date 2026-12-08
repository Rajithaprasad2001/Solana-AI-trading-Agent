"""Signal engine benchmark: python scripts/bench_signals.py  (best of N wall-clock runs, single process).

Uses the pinned Phase 5 snapshot (data/snapshots/phase5_ml.json) so numbers are comparable across runs.
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.data.service import build_default_service  # noqa: E402
from app.data.snapshot import SnapshotMarketData, load_snapshot  # noqa: E402
from app.signals import SignalConfig  # noqa: E402
from app.signals.history import inputs_at, latest_decision, run_history  # noqa: E402
from app.signals.service import SignalService  # noqa: E402

SYMBOL = "SOL/USDT"


def timed(fn, repeat=3):
    best, out = float("inf"), None
    for _ in range(repeat):
        t0 = time.perf_counter()
        out = fn()
        best = min(best, time.perf_counter() - t0)
    return best, out


def main():
    t0 = time.perf_counter()
    data = SnapshotMarketData(build_default_service(), load_snapshot("data/snapshots/phase5_ml.json"))
    print(f"snapshot load + fingerprint verification (3 timeframes)  {time.perf_counter() - t0:6.2f} s")
    for mode in ("veto", "off"):
        svc = SignalService(data, SignalConfig(ml_mode=mode))
        t, ctx = timed(lambda: svc.context(SYMBOL), repeat=2)
        print(f"[ml {mode:4}] context: SMC 1h/4h/1d + 47 features + ML over {ctx.base.bars.n:,} candles  {t:6.2f} s")
        n = ctx.base.bars.n
        t, inp = timed(lambda: inputs_at(ctx, svc.engine, n - 1), repeat=20)
        print(f"[ml {mode:4}] inputs at one candle (3 SMC views + rows)            {t * 1000:7.2f} ms")
        t, _ = timed(lambda: svc.engine.evaluate(inp), repeat=50)
        print(f"[ml {mode:4}] one evaluation (all gates, signal record)            {t * 1000:7.2f} ms")
        t, _ = timed(lambda: latest_decision(ctx, svc.engine, data.source.now_ms()), repeat=2)
        print(f"[ml {mode:4}] latest decision (replays the 168-candle dedupe window) {t:6.2f} s")
        start = int(ctx.base.bars.ts[n - 2000])
        t, dec = timed(lambda: run_history(ctx, svc.engine, start_ms=start), repeat=1)
        print(f"[ml {mode:4}] history 2,000 candles   {t:6.2f} s  ({2000 / t:5.0f} decisions/s)")


if __name__ == "__main__":
    main()
