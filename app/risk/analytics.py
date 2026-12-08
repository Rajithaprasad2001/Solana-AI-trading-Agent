"""Structured risk report for the dashboard (Phases 10-12).

``risk_report`` returns plain JSON. Money and ratios appear twice: as rounded
floats for display, and as exact decimal strings under ``exact``. The schema id
is ``risk_report@1``.
"""

from __future__ import annotations

from app.data.snapshot import iso_utc
from app.risk.engine import RiskEngine
from app.risk.money import ZERO, num, s
from app.risk.portfolio import PortfolioState

SCHEMA = "risk_report@1"


def risk_report(engine: RiskEngine, account: PortfolioState, now_ms: int) -> dict:
    c, mon, ks, costs = engine.config, engine.monitor, engine.kill_switch, engine.costs
    issues = account.check(engine.specs)
    trading_allowed = ks.allows_trading(now_ms)
    status = {"kill_switch": ks.state, "trading_allowed": trading_allowed and not issues,
              "halts": ks.halts, "account_issues": [{"code": a, "detail": b} for a, b in issues],
              "cooldown_until_ms": mon.state.cooldown_until_ms, "cooldown_reason": mon.state.cooldown_reason,
              "mode": "paper"}
    out = {"schema": SCHEMA, "generated_at_ms": int(now_ms), "generated_at": iso_utc(int(now_ms)),
           "validator": engine.name, "currency": account.currency, "risk_status": status,
           "limits": {"risk_per_trade_pct": num(c.risk_per_trade_pct), "max_daily_loss_pct": num(c.max_daily_loss_pct),
                      "max_drawdown_pct": num(c.max_drawdown_pct), "max_open_positions": c.max_open_positions,
                      "max_total_open_risk_pct": num(c.max_total_open_risk_pct),
                      "max_symbol_exposure_pct": num(c.max_symbol_exposure_pct),
                      "max_consecutive_losses": c.max_consecutive_losses},
           "consecutive_losses": mon.state.consecutive_losses,
           "max_drawdown": num(mon.state.max_drawdown_seen),
           "rejection_reasons": engine.rejection_counts(),
           "recent_decisions": list(engine.recent)[-20:],
           "note": "Research defaults, not optimised settings. Paper trading only."}
    if any(code == "portfolio_inconsistent" for code, _ in issues):
        out["error"] = "portfolio_inconsistent: valuation unavailable"
        return out
    equity = account.equity
    open_risk = account.open_risk(costs)
    exposure = account.exposure()
    exact = {"equity": s(equity), "balance": s(account.balance), "available_balance": s(account.available_balance),
             "gross_exposure": s(exposure), "net_exposure": s(account.net_exposure()), "open_risk": s(open_risk),
             "risk_from_marks": s(account.risk_from_marks(costs)), "risk_per_trade": s(equity * c.risk_per_trade_pct),
             "daily_pnl": s(mon.daily_pnl(equity)), "day_start_equity": s(mon.state.day_start_equity),
             "peak_equity": s(mon.state.peak_equity), "current_drawdown": s(mon.drawdown(equity)),
             "max_drawdown": s(mon.state.max_drawdown_seen)}
    pct = (lambda x: num(x / equity)) if equity > 0 else (lambda x: None)
    out.update({
        "account_equity": num(equity), "available_balance": num(account.available_balance),
        "current_exposure": {"gross": num(exposure), "gross_pct": pct(exposure), "net": num(account.net_exposure()),
                             "by_symbol": {sym: num(account.exposure(sym)) for sym in
                                           sorted({p.symbol for p in account.positions})}},
        "open_risk": {"amount": num(open_risk), "pct": pct(open_risk),
                      "limit_pct": num(c.max_total_open_risk_pct)},
        "risk_per_trade": {"pct": num(c.risk_per_trade_pct), "amount": num(equity * c.risk_per_trade_pct)},
        "daily_pnl": {"amount": num(mon.daily_pnl(equity)),
                      "pct": num(mon.daily_pnl(equity) / mon.state.day_start_equity)
                      if mon.state.day_start_equity else None,
                      "realized": num(mon.state.realized_pnl_today),
                      "limit_pct": num(c.max_daily_loss_pct)},
        "current_drawdown": num(mon.drawdown(equity)) if mon.state.peak_equity else num(ZERO),
        "open_positions": [p.to_dict(account.marks.get(p.symbol)) for p in account.positions],
        "exact": exact,
    })
    return out
