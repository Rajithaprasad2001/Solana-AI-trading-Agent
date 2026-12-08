"""CLI (simulation only - nothing here can place an exchange order):

  python -m app.backtest protocol [--lock]                     print / lock the pre-registered protocol
  python -m app.backtest plan --periods train,validation [--modes spot,futures] [--strategies a,b] [--out F]
  python -m app.backtest plan --periods test ...               refused unless the locked protocol matches
  python -m app.backtest plan ... --variant no_account_halts   diagnostic: daily-loss/drawdown halts off
  python -m app.backtest verify [--cuts 3]                     real-data look-ahead + deterministic replay check
  python -m app.backtest report --results F [--out F.md]       markdown report from a results JSON
"""

from __future__ import annotations

import argparse
import json
import sys

from app.core.logging import configure_logging


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.backtest")
    p.add_argument("command", choices=["protocol", "plan", "verify", "report"])
    p.add_argument("--lock", action="store_true")
    p.add_argument("--periods", default="train,validation")
    p.add_argument("--modes", default="spot,futures")
    p.add_argument("--strategies")
    p.add_argument("--out")
    p.add_argument("--results")
    p.add_argument("--cuts", type=int, default=3)
    p.add_argument("--variant", default="configured", choices=["configured", "no_account_halts"])
    args = p.parse_args(argv)
    configure_logging()

    from app.backtest.protocol import ProtocolError, lock, protocol_document, protocol_hash
    if args.command == "protocol":
        if args.lock:
            body = lock()
            print(f"locked {body['sha256']} at {body['locked_at']}")
        else:
            print(json.dumps({"sha256": protocol_hash(), "protocol": protocol_document()}, indent=1, default=str))
        return 0
    if args.command == "report":
        from app.backtest.report import write_report
        print(write_report(args.results, args.out))
        return 0

    from app.backtest.runner import Workspace, lookahead_check, run_plan, write_json
    try:
        ws = Workspace()
        if args.command == "verify":
            out = lookahead_check(ws, cuts=args.cuts)
            print(json.dumps(out, indent=1))
            if args.out:
                write_json(out, args.out)
            return 0 if out["passed"] else 1
        res = run_plan(ws, args.periods.split(","), args.modes.split(","),
                       args.strategies.split(",") if args.strategies else None, variant=args.variant)
    except ProtocolError as exc:
        print(f"protocol error: {exc}", file=sys.stderr)
        return 2
    if args.out:
        print(f"wrote {write_json(res, args.out)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
