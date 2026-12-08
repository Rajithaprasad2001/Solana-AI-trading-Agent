"""CLI: python -m app.data {backfill,update,info,snapshot,verify-snapshot}

  backfill / update / info      [--symbol S] [--timeframe TF ...] [--days N]
  snapshot                      --end UTC [--start UTC] [--timeframe TF ...] [--name N] [--write]
  verify-snapshot               --manifest data/snapshots/NAME.json
"""

from __future__ import annotations

import argparse
import json
import sys

from app.config import get_settings
from app.core.logging import configure_logging
from app.data.service import build_default_service
from app.data.snapshot import (
    DEFAULT_SNAPSHOT_DIR,
    SnapshotError,
    SnapshotMarketData,
    create_snapshot,
    load_snapshot,
    parse_utc,
)
from app.data.timeframes import SUPPORTED_TIMEFRAMES


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(prog="python -m app.data")
    parser.add_argument("command", choices=["backfill", "update", "info", "snapshot", "verify-snapshot"])
    parser.add_argument("--symbol", default=settings.symbol)
    parser.add_argument(
        "--timeframe", nargs="+", default=None, choices=list(SUPPORTED_TIMEFRAMES),
        help="default: the primary timeframe (snapshot: 1h 4h 1d)",
    )
    parser.add_argument("--days", type=int, default=settings.backfill_days)
    parser.add_argument("--end", help="snapshot close-time bound, explicit UTC (2026-12-07T18:00:00Z) or epoch ms")
    parser.add_argument("--start", help="optional earliest open time, explicit UTC")
    parser.add_argument("--name", help="snapshot name (file name under data/snapshots/)")
    parser.add_argument("--notes", default="")
    parser.add_argument("--write", action="store_true", help="save the snapshot manifest")
    parser.add_argument("--manifest", help="snapshot manifest to verify")
    args = parser.parse_args(argv)

    configure_logging()
    service = build_default_service(settings)

    if args.command == "snapshot":
        if not args.end:
            parser.error("snapshot needs --end")
        tfs = args.timeframe or ["1h", "4h", "1d"]
        try:
            snap = create_snapshot(service, args.symbol, tfs, parse_utc(args.end),
                                   start_ms=parse_utc(args.start) if args.start else None,
                                   name=args.name, notes=args.notes)
        except (SnapshotError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(snap.to_dict(), indent=1))
        if args.write:
            path = snap.save(DEFAULT_SNAPSHOT_DIR / f"{args.name or snap.snapshot_id}.json")
            print(f"saved {path}")
        return 0

    if args.command == "verify-snapshot":
        if not args.manifest:
            parser.error("verify-snapshot needs --manifest")
        try:
            out = SnapshotMarketData(service, load_snapshot(args.manifest)).verify()
        except SnapshotError as exc:
            print(f"MISMATCH: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(out, indent=1))
        return 0

    for timeframe in args.timeframe or [settings.primary_timeframe]:
        if args.command == "backfill":
            out = service.backfill(args.symbol, timeframe, days=args.days).to_dict()
        elif args.command == "update":
            out = service.update(args.symbol, timeframe).to_dict()
        else:
            out = service.info(args.symbol, timeframe)
        print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
