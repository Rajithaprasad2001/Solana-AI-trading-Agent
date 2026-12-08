"""Backtest / paper-trading benchmark (single process, synthetic inputs; no market data needed).

    docker compose run --rm dev python scripts/bench_backtest.py
"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.backtest.config import BacktestConfig  # noqa: E402
from app.backtest.engine import candle_rows, run_backtest  # noqa: E402
from app.paper.store import PaperStore  # noqa: E402
from app.paper.trader import PaperTrader  # noqa: E402
from tests.backtest.helpers import T0, frame  # noqa: E402
from tests.backtest.test_simulation import _causal_strategy, _walk  # noqa: E402


def main() -> None:
    n = 20_000
    df = frame(_walk(n, 4))
    st = _causal_strategy(df)
    print(f"synthetic 1h candles: {n:,}; actionable signals: {len(st.signals):,}")
    for mode in ("spot", "futures"):
        t = time.perf_counter()
        r = run_backtest(df, st, config=BacktestConfig(mode=mode))
        dt = time.perf_counter() - t
        print(f"backtest {mode:<8} {dt:6.2f} s  ({n / dt:,.0f} candles/s, {1e6 * dt / n:.0f} us/candle)  "
              f"trades {len(r.trades)}")
    t = time.perf_counter()
    rows = candle_rows(df, "1h", None, None)
    print(f"candle conversion (Decimal) {time.perf_counter() - t:.2f} s")

    with tempfile.TemporaryDirectory() as d:
        store = PaperStore(Path(d) / "bench.sqlite")
        trader = PaperTrader.create(store, config=BacktestConfig(), start_after_close_ts=T0, strategy="bench")
        trader.command("enable", by="bench", reason="benchmark", now_ms=T0)
        m = 2_000
        t = time.perf_counter()
        trader.process(rows[:m], st.signals)
        dt = time.perf_counter() - t
        print(f"paper process+commit {m} candles: {dt:.2f} s  ({1000 * dt / m:.1f} ms/candle, one SQLite "
              f"transaction per candle, synchronous=FULL)")
        t = time.perf_counter()
        PaperTrader(store).process(rows[m:m + 1], st.signals)
        print(f"paper restart + 1 candle (load state, process, commit): {1000 * (time.perf_counter() - t):.1f} ms")


if __name__ == "__main__":
    main()
