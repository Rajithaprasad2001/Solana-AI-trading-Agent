"""CLI: python -m app.risk {config,size,signals}

    config    print the risk configuration and instrument spec (research defaults)
    size      position size + R:R target ladder for one hypothetical trade
    signals   run the signal history on a pinned snapshot and pass every BUY/SELL signal
              through the risk engine with a flat paper account (no outcomes simulated)

Nothing here places or sends orders.
"""

from __future__ import annotations

import argparse
import collections
import json
import statistics
import sys
import time

from app.risk.config import DEFAULT_SPECS, Costs, RiskConfig
from app.risk.engine import RiskEngine
from app.risk.killswitch import KillSwitch
from app.risk.money import D, RiskInputError
from app.risk.portfolio import PortfolioState
from app.risk.sizing import size_position
from app.risk.stops import round_stop, validate_stop
from app.risk.targets import rr_ladder


def _size(args, cfg: RiskConfig) -> int:
    spec, costs = DEFAULT_SPECS[args.symbol], Costs.from_config(cfg)
    try:
        stop = round_stop(args.side, D(args.stop, "stop"), spec.tick_size)
        issues = validate_stop(args.side, args.entry, stop, cfg)
        size = size_position(side=args.side, equity=args.equity, entry=args.entry, stop=stop,
                             risk_pct=args.risk_pct or cfg.risk_per_trade_pct, costs=costs, spec=spec)
    except RiskInputError as exc:
        print(json.dumps({"error": exc.code, "detail": exc.detail}, indent=1))
        return 1
    print(json.dumps({"size": size.to_dict(), "stop_issues": [{"code": c, "detail": d} for c, d in issues],
                      "targets": rr_ladder(args.side, args.entry, stop, cfg.rr_research_set, costs, spec.tick_size),
                      "costs": costs.to_dict()}, indent=1))
    return 0


def _signals(args, cfg: RiskConfig) -> int:
    from app.config import get_settings
    from app.data.service import build_default_service
    from app.data.snapshot import SnapshotMarketData, iso_utc, load_snapshot, parse_utc
    from app.signals.config import SignalConfig
    from app.signals.service import SignalService

    data = SnapshotMarketData(build_default_service(get_settings()), load_snapshot(args.snapshot))
    service = SignalService(data, SignalConfig(ml_mode=args.ml_mode))
    t0 = time.perf_counter()
    decisions = service.history(args.symbol, start_ms=parse_utc(args.start) if args.start else None)
    signals = [d.signal for d in decisions if d.signal and d.signal.is_actionable]
    t_hist = time.perf_counter() - t0

    approved, codes, rows = 0, collections.Counter(), []
    t1 = time.perf_counter()
    for sig in signals:
        ks = KillSwitch()
        ks.enable(by="app.risk signals", reason="research evaluation of historical signals (in memory)",
                  now_ms=sig.signal_ts)
        engine = RiskEngine(cfg, kill_switch=ks)
        account = PortfolioState(balance=args.equity, as_of_ms=sig.signal_ts)
        d = engine.evaluate(sig, account=account, now_ms=sig.signal_ts, market_price=sig.entry_reference,
                            market_ts=sig.signal_ts)
        if d.approved:
            approved += 1
            z = d.plan["size"]
            rows.append({"qty": float(z["quantity"]), "notional": float(z["notional"]),
                         "loss": float(z["max_expected_loss"]), "limited_by": z["limited_by"],
                         "net_rr": float(d.plan["risk_reward"]["net"])})
        codes.update(r["code"] for r in d.reasons)
    t_risk = time.perf_counter() - t1
    med = (lambda k: round(statistics.median(r[k] for r in rows), 4)) if rows else (lambda k: None)
    print(json.dumps({
        "snapshot": data.snapshot.snapshot_id, "end": iso_utc(data.snapshot.end_ms), "ml_mode": args.ml_mode,
        "risk_config_id": cfg.id, "equity": args.equity, "signals": len(signals), "approved": approved,
        "rejected": len(signals) - approved, "rejection_codes": dict(codes.most_common()),
        "approved_median": {"quantity": med("qty"), "notional": med("notional"), "max_expected_loss": med("loss"),
                            "net_rr": med("net_rr")},
        "limited_by": dict(collections.Counter(r["limited_by"] for r in rows)),
        "seconds": {"signal_history": round(t_hist, 1), "risk_evaluations": round(t_risk, 3),
                    "per_evaluation_ms": round(1000 * t_risk / max(1, len(signals)), 3)},
        "note": "flat paper account per signal; no fills or outcomes simulated (Phase 9/backtest)"},
        indent=1))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.risk")
    p.add_argument("command", choices=["config", "size", "signals"])
    p.add_argument("--symbol", default="SOL/USDT")
    p.add_argument("--side", choices=["BUY", "SELL"], default="BUY")
    p.add_argument("--equity", default="10000")
    p.add_argument("--entry")
    p.add_argument("--stop")
    p.add_argument("--risk-pct")
    p.add_argument("--snapshot", default="data/snapshots/phase5_ml.json")
    p.add_argument("--start", help="signals: first decision candle (explicit UTC)")
    p.add_argument("--ml-mode", default="veto", choices=["off", "veto", "confirm", "signal"])
    args = p.parse_args(argv)
    cfg = RiskConfig()
    if args.command == "config":
        print(json.dumps({"config_id": cfg.id, "config": cfg.to_dict(),
                          "instruments": {k: v.to_dict() for k, v in DEFAULT_SPECS.items()},
                          "note": "research defaults, not optimised or proven settings"}, indent=1))
        return 0
    if args.command == "size":
        if not (args.entry and args.stop):
            p.error("size needs --entry and --stop (a position is never sized without a stop)")
        return _size(args, cfg)
    return _signals(args, cfg)


if __name__ == "__main__":
    sys.exit(main())

