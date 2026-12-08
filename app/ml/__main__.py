"""CLI for the pre-registered ML experiment (docs/ML.md) on pinned data snapshots.

  python -m app.ml run       [--end UTC | --snapshot FILE] [--start UTC] [--no-register] [--publish NAME] [--refresh]
  python -m app.ml dataset   [--end UTC | --snapshot FILE] [--start UTC]       dataset fingerprint only (fast)
  python -m app.ml reproduce --reference RESULTS.json --snapshot FILE [--rel-tol X]

Every run is pinned to a data snapshot (app/data/snapshot.py). ``--end`` is the
close-time bound in explicit UTC (e.g. 2026-12-07T18:00:00Z); without it the
bound is the close of the latest cached 1h candle. The manifest is stored with
the results. Outputs go to a new folder models/registry/experiments/<run_id>/;
historical results are never overwritten.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from app.config import get_settings
from app.core.logging import configure_logging
from app.data.service import build_default_service
from app.data.snapshot import SnapshotError, SnapshotMarketData, load_snapshot, parse_utc
from app.features.schema import load_default_schema
from app.ml.registry import ModelRegistry
from app.ml.runner import build_snapshot_dataset, publish, reproduce, resolve_snapshot, run_experiment, schema_timeframes


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(prog="python -m app.ml")
    parser.add_argument("command", choices=["run", "dataset", "reproduce"])
    parser.add_argument("--symbol", default=settings.symbol)
    parser.add_argument("--end", help="close-time bound, explicit UTC (2026-12-07T18:00:00Z) or epoch ms")
    parser.add_argument("--start", help="earliest candle open time, explicit UTC (default: all cached history)")
    parser.add_argument("--snapshot", help="snapshot manifest (data/snapshots/*.json) to run on")
    parser.add_argument("--refresh", action="store_true", help="update cached candles before pinning (run only)")
    parser.add_argument("--no-register", action="store_true", help="do not add the models to the registry")
    parser.add_argument("--publish", metavar="NAME", help="also write docs/reports/NAME_{results.json,evaluation.md}")
    parser.add_argument("--reference", help="stored results JSON to reproduce")
    parser.add_argument("--rel-tol", type=float, default=0.0, help="float tolerance for reproduce (default exact)")
    args = parser.parse_args(argv)
    configure_logging()

    data = build_default_service(settings)
    schema = load_default_schema()
    try:
        if args.command == "reproduce":
            if not (args.reference and args.snapshot):
                parser.error("reproduce needs --reference and --snapshot")
            snap = SnapshotMarketData(data, load_snapshot(args.snapshot))
            summary = reproduce(snap, args.symbol, json.loads(Path(args.reference).read_text()),
                                schema=schema, rel_tol=args.rel_tol)
            print(json.dumps(summary, indent=1, default=str))
            return 0 if summary["reproduced"] else 1

        if args.refresh:
            if args.command != "run" or args.end or args.snapshot:
                parser.error("--refresh only makes sense for an unpinned run (no --end / --snapshot)")
            for tf in schema_timeframes(schema):
                data.update(args.symbol, tf)
        snapshot = resolve_snapshot(
            data, args.symbol, schema,
            end_ms=parse_utc(args.end) if args.end else None,
            start_ms=parse_utc(args.start) if args.start else None,
            snapshot=load_snapshot(args.snapshot) if args.snapshot else None)
        snap = SnapshotMarketData(data, snapshot)
    except (SnapshotError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(f"snapshot {snapshot.snapshot_id}  end {snapshot.to_dict()['end']}  fingerprint {snapshot.fingerprint[:16]}…")
    if args.command == "dataset":
        ds = build_snapshot_dataset(snap, args.symbol, schema)
        print(json.dumps({"dataset_fingerprint": ds.fingerprint, "feature_schema_id": schema.id, **ds.info},
                         indent=1, default=str))
        return 0

    registry = None if args.no_register else ModelRegistry()
    run_id, results, out = run_experiment(snap, args.symbol, schema=schema, registry=registry)
    print(f"run {run_id}: {results['selection']['verdict']}")
    print(f"dataset fingerprint {results['dataset']['fingerprint']}")
    print(f"results: {out}/results.json  report: {out}/report.md  snapshot: {out}/snapshot.json")
    if args.publish:
        try:
            for path in publish(out, args.publish):
                print(f"published {path}")
        except FileExistsError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
