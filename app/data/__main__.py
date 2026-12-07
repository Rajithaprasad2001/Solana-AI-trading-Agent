"""CLI: python -m app.data {backfill,update,info} [--symbol S] [--timeframe TF ...] [--days N]"""

from __future__ import annotations

import argparse
import json
import sys

from app.config import get_settings
from app.core.logging import configure_logging
from app.data.service import build_default_service
from app.data.timeframes import SUPPORTED_TIMEFRAMES


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(prog="python -m app.data")
    parser.add_argument("command", choices=["backfill", "update", "info"])
    parser.add_argument("--symbol", default=settings.symbol)
    parser.add_argument(
        "--timeframe", nargs="+", default=[settings.primary_timeframe],
        choices=list(SUPPORTED_TIMEFRAMES),
    )
    parser.add_argument("--days", type=int, default=settings.backfill_days)
    args = parser.parse_args(argv)

    configure_logging()
    service = build_default_service(settings)

    for timeframe in args.timeframe:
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
