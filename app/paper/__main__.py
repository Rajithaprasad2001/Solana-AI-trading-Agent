"""CLI (paper only - simulated fills, never an exchange order):

  python -m app.paper init   [--name default] [--balance 10000] [--mode spot|futures] [--strategy ml_smc|smc_only]
  python -m app.paper enable --by NAME --reason TEXT       kill switch: DISABLED -> ENABLED (paper mode)
  python -m app.paper disable|kill|resume --by NAME --reason TEXT
  python -m app.paper step                                 process every 1h candle closed since the last step
  python -m app.paper run [--interval 60] [--max-steps N]  loop: step, sleep, repeat (Ctrl-C to stop)
  python -m app.paper status [--live-price] [--json]       monitoring snapshot
  python -m app.paper events [--tail 20] | trades [--tail 20]

State lives in data/paper/<name>.sqlite (git-ignored). An existing account is never overwritten.

  --store postgres   (opt-in, Phase 10) keep the account in PostgreSQL (DATABASE_URL) instead of SQLite.
                     Same commands, same simulation; the default stays --store sqlite.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from app.core.logging import configure_logging

ROOT = Path("data/paper")


def _store(name: str, backend: str = "sqlite"):
    if backend == "postgres":
        from app.db.session import get_engine
        from app.paper.pg_store import PostgresPaperStore
        return PostgresPaperStore(get_engine(), name)
    from app.paper.store import PaperStore
    return PaperStore(ROOT / f"{name}.sqlite")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.paper")
    p.add_argument("command", choices=["init", "enable", "disable", "kill", "resume", "step", "run", "status",
                                       "events", "trades"])
    p.add_argument("--name", default="default")
    p.add_argument("--balance", default="10000")
    p.add_argument("--mode", choices=["spot", "futures"], default="spot")
    p.add_argument("--strategy", choices=["ml_smc", "smc_only"], default="ml_smc")
    p.add_argument("--by")
    p.add_argument("--reason")
    p.add_argument("--interval", type=int, default=60)
    p.add_argument("--max-steps", type=int)
    p.add_argument("--live-price", action="store_true")
    p.add_argument("--json", action="store_true")
    p.add_argument("--tail", type=int, default=20)
    p.add_argument("--store", choices=["sqlite", "postgres"], default="sqlite")
    args = p.parse_args(argv)
    configure_logging()

    from app.backtest.config import BacktestConfig
    from app.paper.store import StoreError, StoreLocked
    from app.paper.trader import LiveSignalProvider, PaperTrader
    try:
        store = _store(args.name, args.store)
    except Exception as exc:  # noqa: BLE001 - e.g. DATABASE_URL missing; the message never holds the password
        print(f"error: {exc}", file=sys.stderr)
        return 1
    try:
        if args.command == "init":
            from app.config import get_settings
            from app.data.service import build_default_service
            from app.data.timeframes import floor_to_timeframe
            data = build_default_service(get_settings())
            start = floor_to_timeframe(data.source.now_ms(), "1h")       # only candles closing after now
            PaperTrader.create(store, config=BacktestConfig(mode=args.mode, initial_balance=args.balance),
                               start_after_close_ts=start, strategy=args.strategy)
            created = str(store.path) if store.backend == "sqlite" else f"postgres:{store.name}"
            print(json.dumps({"created": created, "mode": args.mode, "strategy": args.strategy,
                              "balance": args.balance, "kill_switch": "DISABLED (enable it to allow paper orders)",
                              "first_candle_close_after": start}, indent=1))
            return 0
        trader = PaperTrader(store)
        if args.command in ("enable", "disable", "kill", "resume"):
            if not (args.by and args.reason):
                p.error(f"{args.command} needs --by and --reason")
            print(json.dumps(trader.command(args.command, by=args.by, reason=args.reason), indent=1))
            return 0
        if args.command in ("step", "run"):
            from app.config import get_settings
            from app.data.service import build_default_service
            data = build_default_service(get_settings())
            provider = LiveSignalProvider(data, ml_mode="veto" if trader.meta["strategy"] == "ml_smc" else "off")
            steps = 0
            while True:
                out = trader.step(data, provider)
                print(json.dumps(out, default=str), flush=True)
                steps += 1
                if args.command == "step" or (args.max_steps and steps >= args.max_steps):
                    return 0
                time.sleep(args.interval)
        if args.command == "status":
            from app.paper.monitor import status
            price = None
            if args.live_price:
                from app.data.exchange import CcxtExchangeSource
                price = CcxtExchangeSource().fetch_last_price(trader.config.symbol)
            st = status(store, live_price=price)
            print(json.dumps(st if args.json else {k: st[k] for k in ("account", "market", "current_signal", "risk",
                                                                      "open_positions", "health")},
                             indent=1, default=str))
            return 0
        rows = store.tail_events(args.tail) if args.command == "events" else store.tail_trades(args.tail)
        for row in rows:
            print(row)
        return 0
    except (StoreError, StoreLocked) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
