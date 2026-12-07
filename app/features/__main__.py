"""CLI:
  python -m app.features schema --write | --check
  python -m app.features stats   [--symbol S]     missing-value stats on cached history
  python -m app.features latest  [--symbol S]     latest live feature row
"""

from __future__ import annotations

import argparse
import sys
import time

import pandas as pd

from app.config import get_settings
from app.core.logging import configure_logging
from app.data.service import build_default_service
from app.features.pipeline import missing_value_stats, valid_mask
from app.features.schema import DEFAULT_SCHEMA_PATH, load_default_schema, write_default_schema
from app.features.service import FeatureService


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(prog="python -m app.features")
    parser.add_argument("command", choices=["schema", "stats", "latest"])
    parser.add_argument("--symbol", default=settings.symbol)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)
    configure_logging()

    if args.command == "schema":
        if args.write:
            print(f"wrote {write_default_schema()}")
        schema = load_default_schema()
        print(f"{schema.id}  features={len(schema.feature_order)}  file={DEFAULT_SCHEMA_PATH}")
        return 0

    service = FeatureService(build_default_service(settings))
    pd.set_option("display.width", 160)
    pd.set_option("display.max_rows", 100)

    if args.command == "stats":
        t0 = time.perf_counter()
        frame = service.build_dataset(args.symbol)
        elapsed = time.perf_counter() - t0
        mask = valid_mask(frame, service.schema)
        print(f"schema {service.schema.id}")
        print(f"rows {len(frame)}  valid {int(mask.sum())}  invalid {int((~mask).sum())}  build_seconds {elapsed:.3f}")
        if mask.any():
            print(f"first fully valid row {frame.loc[mask, 'datetime'].iloc[0]}  last {frame['datetime'].iloc[-1]}")
        print(missing_value_stats(frame, service.schema).to_string(index=False))
        return 0

    latest = service.latest(args.symbol)
    print(f"schema {latest.schema_id}")
    print(f"candle {pd.Timestamp(latest.candle_open_ms, unit='ms', tz='UTC')}")
    print(latest.X.T.rename(columns={0: "value"}).to_string())
    return 0


if __name__ == "__main__":
    sys.exit(main())
