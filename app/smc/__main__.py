"""CLI: python -m app.smc {report,stats,mtf,chart,verify} [options]

  report  confluence report (analysis only) for the latest closed base candle
  stats   object counts / runtime per timeframe
  mtf     how often the higher-timeframe trends agree with the base trend
  chart   chart drawing objects (JSON)
  verify  non-repainting replay + future-perturbation checks on cached candles

Reads the local candle cache (python -m app.data backfill ...). Never trades.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone

from app.config import get_settings
from app.core.logging import configure_logging
from app.data.service import build_default_service
from app.smc.mtf import normalize_timeframe
from app.smc.service import SMCService
from app.smc.verify import perturb_check, replay_check, sample_cuts

TIMEFRAMES = ["5m", "15m", "1h", "4h", "1d", "1D"]


def _ms(text: str | None) -> int | None:
    if text is None:
        return None
    if text.isdigit():
        return int(text)
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(prog="python -m app.smc")
    parser.add_argument("command", choices=["report", "stats", "mtf", "chart", "verify"])
    parser.add_argument("--symbol", default=settings.symbol)
    parser.add_argument("--timeframe", nargs="+", default=None, choices=TIMEFRAMES,
                        help="stats/chart/verify: timeframes (default: primary)")
    parser.add_argument("--base", default=None, choices=TIMEFRAMES, help="report/mtf: base timeframe")
    parser.add_argument("--htf", nargs="*", default=["4h", "1d"], choices=TIMEFRAMES, help="report/mtf: context")
    parser.add_argument("--as-of", default=None, help="ISO time or epoch ms (default: now)")
    parser.add_argument("--limit", type=int, default=None, help="max candles per timeframe (default: all cached)")
    parser.add_argument("--since", default=None, help="chart: only objects reaching this time")
    parser.add_argument("--active-only", action="store_true", help="chart: only valid zones/levels")
    parser.add_argument("--cuts", type=int, default=100, help="verify: sampled cut points per timeframe")
    parser.add_argument("--refresh", action="store_true", help="update the candle cache first (public data)")
    args = parser.parse_args(argv)

    configure_logging()
    service = SMCService(build_default_service(settings))
    as_of = _ms(args.as_of)
    timeframes = [normalize_timeframe(t) for t in (args.timeframe or [settings.primary_timeframe])]
    base = normalize_timeframe(args.base or settings.primary_timeframe)

    if args.command == "report":
        out = service.report(args.symbol, base, args.htf, as_of=as_of, limit=args.limit, refresh=args.refresh)
    elif args.command == "mtf":
        out = service.multi(args.symbol, base, args.htf, as_of=as_of, limit=args.limit,
                            refresh=args.refresh).alignment_summary()
    elif args.command == "stats":
        out = [service.analyze(args.symbol, tf, as_of=as_of, limit=args.limit, refresh=args.refresh).summary()
               for tf in timeframes]
    elif args.command == "chart":
        out = [service.chart(args.symbol, tf, as_of=as_of, limit=args.limit, since_ts=_ms(args.since),
                             active_only=args.active_only, refresh=args.refresh) for tf in timeframes]
    else:
        out = []
        for tf in timeframes:
            candles, _ = service.candles(args.symbol, tf, as_of=as_of, limit=args.limit, refresh=args.refresh)
            cuts = sample_cuts(len(candles), args.cuts, seed=1)
            kw = {"symbol": args.symbol, "timeframe": tf, "config": service.config, "cuts": cuts}
            out.append(replay_check(candles, **kw))
            out.append(perturb_check(candles, **kw))
    print(json.dumps(out, indent=2, default=str))
    if args.command == "verify" and any(r["mismatches"] for r in out):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
