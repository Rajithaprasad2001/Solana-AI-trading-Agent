"""CLI (analysis only - no orders are created anywhere):

  python -m app.signals latest  [--refresh]                                 decision at the latest closed 1h candle
  python -m app.signals history --end UTC | --snapshot FILE [--start UTC] [--out FILE.jsonl]
  python -m app.signals verify  --end UTC | --snapshot FILE [--bars N] [--cuts N]   replay + perturbation

Common options: --symbol, --ml-mode {off,veto,confirm,signal}, --ml-model MODEL_ID.
``--end`` pins the data (close-time bound, explicit UTC) through a read-only snapshot.
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
import time

from app.config import get_settings
from app.core.logging import configure_logging
from app.data.service import build_default_service
from app.data.snapshot import SnapshotError, SnapshotMarketData, create_snapshot, iso_utc, load_snapshot, parse_utc
from app.data.timeframes import timeframe_to_ms
from app.signals.config import ML_MODES, SignalConfig
from app.signals.history import decisions_frame, required_timeframes
from app.signals.service import SignalService
from app.signals.verify import perturb_check, replay_check, sample_cuts


def _summary(decision) -> dict:
    s = decision.signal
    out = {"as_of": iso_utc(decision.as_of_ts), "status": decision.status, "issues": decision.issues}
    if s:
        out.update(direction=s.direction, entry=s.entry_reference, stop_loss=s.stop_loss, take_profit=s.take_profit,
                   risk_reward_net=s.risk_reward_net, confidence=(s.confidence or {}).get("level"),
                   reasons=[r["code"] for r in s.reasons][:8], signal_id=s.signal_id)
    return out


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    p = argparse.ArgumentParser(prog="python -m app.signals")
    p.add_argument("command", choices=["latest", "history", "verify"])
    p.add_argument("--symbol", default=settings.symbol)
    p.add_argument("--ml-mode", choices=ML_MODES, default=SignalConfig().ml_mode)
    p.add_argument("--ml-model", help="registered model id (default: the pre-stated selection rule)")
    p.add_argument("--refresh", action="store_true", help="latest: update the cache from Binance public data first")
    p.add_argument("--end", help="close-time bound, explicit UTC (2026-12-07T18:00:00Z)")
    p.add_argument("--snapshot", help="snapshot manifest to read candles from")
    p.add_argument("--start", help="history: first decision candle (explicit UTC)")
    p.add_argument("--out", help="history: write every BUY/SELL signal (full record) as JSON lines")
    p.add_argument("--bars", type=int, default=300, help="verify: decision candles to check")
    p.add_argument("--cuts", type=int, default=10, help="verify: random cut points")
    p.add_argument("--json", action="store_true", help="latest: print the full decision record")
    args = p.parse_args(argv)
    configure_logging()

    config = SignalConfig(ml_mode=args.ml_mode)
    data = build_default_service(settings)
    try:
        if args.command != "latest":
            if bool(args.end) == bool(args.snapshot):
                p.error(f"{args.command} needs exactly one of --end / --snapshot")
            from app.features.schema import load_default_schema
            snap = (load_snapshot(args.snapshot) if args.snapshot else
                    create_snapshot(data, args.symbol, required_timeframes(config, load_default_schema()),
                                    parse_utc(args.end)))
            data = SnapshotMarketData(data, snap)
            print(f"snapshot {snap.snapshot_id} (end {iso_utc(snap.end_ms)})")
        service = SignalService(data, config, ml_model_id=args.ml_model)
    except (SnapshotError, ValueError, LookupError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if service.ml_source is not None:
        print(f"ML model {service.ml_source.info['model_id']} (mode {config.ml_mode}, research candidate)")

    if args.command == "latest":
        d = service.latest(args.symbol, refresh=args.refresh)
        print(json.dumps(d.to_dict() if args.json else _summary(d), indent=1, default=str))
        return 0

    if args.command == "history":
        t0 = time.perf_counter()
        decisions = service.history(args.symbol, start_ms=parse_utc(args.start) if args.start else None)
        df = decisions_frame(decisions)
        reasons = collections.Counter(r["code"] for d in decisions if d.signal for r in d.signal.reasons)
        print(json.dumps({"decisions": len(df), "seconds": round(time.perf_counter() - t0, 1),
                          "status": df["status"].value_counts().to_dict(),
                          "direction": df["direction"].value_counts().to_dict(),
                          "issues": collections.Counter(i["code"] for d in decisions for i in d.issues),
                          "hold_reasons_all_gates": dict(reasons.most_common(20))}, indent=1, default=str))
        if args.out:
            with open(args.out, "w") as fh:
                for d in decisions:
                    if d.signal and d.signal.is_actionable:
                        fh.write(json.dumps(d.signal.to_dict(), default=str) + "\n")
            print(f"wrote {args.out}")
        return 0

    # verify
    ctx = service.context(args.symbol)
    bars = ctx.base.bars
    step = timeframe_to_ms(config.base_timeframe)
    start = int(bars.ts[max(0, bars.n - args.bars)])
    candles = {tf: data.get_candles(args.symbol, tf) for tf in required_timeframes(config, service.schema)}
    cuts = sample_cuts(bars.n - (bars.n - args.bars if bars.n > args.bars else 0), args.cuts)
    kw = dict(cuts=cuts, schema=service.schema, ml_source=service.ml_source, start_ms=start)
    results = [replay_check(candles, args.symbol, service.engine, **kw),
               perturb_check(candles, args.symbol, service.engine, **kw)]
    print(json.dumps({"start": iso_utc(start), "end": iso_utc(int(bars.ts[-1]) + step), "results": results},
                     indent=1))
    return 0 if all(r["mismatches"] == 0 for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
