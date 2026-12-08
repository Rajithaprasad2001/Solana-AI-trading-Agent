"""Database CLI (PostgreSQL, opt-in; needs DATABASE_URL):

  python -m app.db upgrade [REV]            apply migrations (default: head)
  python -m app.db downgrade REV            revert migrations (e.g. base); asks for --yes
  python -m app.db current                  connectivity + current revision
  python -m app.db import-candles [--symbol SOL/USDT] [--timeframes 1h,4h,1d]   from the Parquet cache (read-only)
  python -m app.db import-backtests --results docs/reports/phase9_backtest_results.json   (read-only)

Source files are never modified. Errors never print the database password.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from app.core.logging import configure_logging

ROOT = Path(__file__).resolve().parents[2]


def alembic_config(connection=None):
    from alembic.config import Config
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "app" / "db" / "migrations"))
    if connection is not None:
        cfg.attributes["connection"] = connection
    return cfg


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.db")
    p.add_argument("command", choices=["upgrade", "downgrade", "current", "import-candles", "import-backtests"])
    p.add_argument("revision", nargs="?")
    p.add_argument("--yes", action="store_true", help="confirm a downgrade (drops Phase 10 tables)")
    p.add_argument("--symbol", default=None)
    p.add_argument("--timeframes", default="1h,4h,1d")
    p.add_argument("--results", default="docs/reports/phase9_backtest_results.json")
    args = p.parse_args(argv)
    configure_logging()

    from alembic import command

    from app.db.config import DatabaseConfigError
    from app.db.importers import ImportConflict
    from app.db.session import DatabaseError, get_engine, ping
    try:
        if args.command == "upgrade":
            command.upgrade(alembic_config(), args.revision or "head")
            print(json.dumps(ping(get_engine())))
            return 0
        if args.command == "downgrade":
            if not args.revision:
                p.error("downgrade needs a target revision (e.g. base)")
            if not args.yes:
                print("refused: a downgrade drops tables created by later migrations (and their rows). "
                      "Re-run with --yes after a backup.", file=sys.stderr)
                return 2
            command.downgrade(alembic_config(), args.revision)
            print(json.dumps(ping(get_engine())))
            return 0
        if args.command == "current":
            st = ping(get_engine())
            print(json.dumps(st))
            return 0 if st["ok"] else 1
        if args.command == "import-candles":
            from app.config import get_settings
            from app.db.importers import import_candles_from_cache
            settings = get_settings()
            symbol = args.symbol or settings.symbol
            for tf in [t.strip() for t in args.timeframes.split(",") if t.strip()]:
                res = import_candles_from_cache(get_engine(), settings.data_cache_dir, exchange=settings.exchange_id,
                                                symbol=symbol, timeframe=tf)
                print(json.dumps({"symbol": res.symbol, "timeframe": res.timeframe, "source_rows": res.source_rows,
                                  "inserted": res.inserted, "already_stored": res.already_stored}))
            return 0
        if args.command == "import-backtests":
            from app.db.importers import import_backtest_results
            res = import_backtest_results(get_engine(), args.results)
            print(json.dumps({"source": res.source, "runs": res.runs, "inserted": res.inserted,
                              "already_imported": res.already_imported}))
            return 0
    except (DatabaseConfigError, DatabaseError, ImportConflict) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - never echo connection strings
        from sqlalchemy.exc import SQLAlchemyError
        if isinstance(exc, SQLAlchemyError):
            print(f"error: database error ({type(exc).__name__})", file=sys.stderr)
            return 1
        raise
    return 1


if __name__ == "__main__":
    sys.exit(main())
