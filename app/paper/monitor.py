"""Paper-trading monitoring snapshot (for the CLI now, the FastAPI/React dashboard later)."""

from __future__ import annotations

import json
from collections import OrderedDict

from app.data.snapshot import iso_utc
from app.paper.store import PaperStore, wall_ms
from app.paper.trader import PaperTrader, recent_risk_decision
from app.risk.config import Costs
from app.risk.money import D, num, s


def status(store: PaperStore, *, live_price=None, now_ms: int | None = None) -> dict:
    trader = PaperTrader(store)
    last, sim = trader.simulation()
    meta = trader.meta
    acct = sim.account
    symbol = trader.config.symbol
    last_close = sim.last_candle.close if sim.last_candle else None
    price = D(live_price) if live_price is not None else last_close
    marks = {symbol: price} if price is not None else {}
    now = now_ms or wall_ms()

    positions = []
    for p in acct.positions.values():
        positions.append({**{k: v for k, v in p.to_state().items() if k not in ("exits", "meta")},
                          "unrealized_pnl": s(p.unrealized(price)) if price is not None else None,
                          "signal_id": p.meta.get("signal_id"), "model_id": p.meta.get("model_id")})
    equity = acct.equity(marks) if marks or not acct.positions else None
    balance = acct.cash if acct.mode == "spot" else acct.wallet
    costs = Costs.from_config(trader.risk_config)

    days = OrderedDict()
    for ts, eq in store.query("SELECT ts, equity FROM equity ORDER BY ts"):
        days[iso_utc(ts - 1)[:10]] = eq
    daily, prev = [], meta["backtest_config"]["initial_balance"]
    for day, eq in list(days.items()):
        daily.append({"day": day, "equity": num(D(eq), 2), "pnl": num(D(eq) - D(prev), 2)})
        prev = eq
    trades = [json.loads(r[0]) for r in store.query("SELECT data FROM trades ORDER BY exit_ts DESC LIMIT 10")]
    dec = store.query("SELECT data FROM decisions ORDER BY close_ts DESC LIMIT 1")
    ks = sim.risk.kill_switch
    return {
        "account": {"name": store.path.stem, "mode": acct.mode, "strategy": meta["strategy"], "real_orders": False,
                    "initial_balance": meta["backtest_config"]["initial_balance"],
                    "equity": s(equity), "balance": s(balance), "available_balance": s(acct.available(marks)),
                    "realized_pnl": s(acct.realized_pnl),
                    "unrealized_pnl": s(acct.unrealized(marks)) if marks else None,
                    "exposure": s(acct.exposure(marks)) if marks else None,
                    "open_risk": s(acct.open_risk(marks, costs.fee_rate, costs.stop_slippage)) if marks else None,
                    "peak_equity": s(sim.peak_equity), "fees": s(acct.fees_paid), "slippage": s(acct.slippage_paid),
                    "funding": s(acct.funding_paid), "trades_closed": acct.trades_closed},
        "market": {"symbol": symbol, "last_closed_candle_close": s(last_close),
                   "last_closed_candle_time": iso_utc(last), "live_price": s(D(live_price)) if live_price else None,
                   "price_used": "live ticker" if live_price is not None else "last closed candle"},
        "current_signal": json.loads(dec[0][0]) if dec else None,
        "last_risk_decision": recent_risk_decision(store),
        "open_positions": positions,
        "pending_orders": [o.to_state() for o in sim.pending],
        "daily_performance": daily[-14:],
        "recent_trades": [{k: t.get(k) for k in ("position_id", "side", "entry_ts", "exit_ts", "entry_price",
                                                 "avg_exit_price", "net_pnl", "r_multiple", "exit_reasons")}
                          for t in trades],
        "risk": {"kill_switch": ks.state, "halts": ks.halts, "trading_allowed": ks.allows_trading(now),
                 "consecutive_losses": sim.risk.monitor.state.consecutive_losses,
                 "max_drawdown_seen": s(sim.risk.monitor.state.max_drawdown_seen)},
        "counters": dict(sim.stats), "rejections": dict(sim.rejections), "risk_rejections": dict(sim.risk_rejections),
        "health": store.health(),
    }


__all__ = ["status"]
