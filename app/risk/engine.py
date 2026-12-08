"""RiskEngine: the independent risk validator between the signal engine and paper trading.

    Signal ──► RiskEngine.evaluate(signal, account, now, market price) ──► RiskDecision
           ──► PaperOrderIntent.from_approval (app.signals.interfaces; paper only, Phase 9)

The engine never imports the signal engine's rules. It reads a Signal as data
(direction, levels, timestamps) and applies its own checks, in this order:

    R1 account     balance/equity valid, positions consistent      (else halt: portfolio_inconsistent)
    R2 market      price finite > 0, timestamp present, fresh, not in the future  (invalid -> halt)
    R3 signal      actionable, not marked executable, supported symbol, shorts allowed,
                   within its validity window, market price close to the entry reference
    R4 limits      drawdown (halt, manual), daily loss (halt until next UTC day),
                   consecutive losses / cooldown
    R5 kill switch must be ENABLED (default DISABLED)
    R6 portfolio   max open positions, no opposite position in the same symbol
    R7 stop        from the signal or a configured method; correct side, within % and ATR limits,
                   not already breached; rounded away from entry; never widened to fit
    R8 target      signal target or R:R target (net of costs); net R:R >= minimum
    R9 size        risk budget = min(equity x risk %, open-risk room, daily-loss room, drawdown room);
                   quantity from the net loss per unit; capped by exposure and available balance;
                   instrument minimums

Every failed check adds a reason code and detail. Any unexpected error rejects
the signal and halts trading (fail closed: ``risk_calculation_failed``).
Approval requires every check to pass. The decision is bound to the signal's id
and content hash.
"""

from __future__ import annotations

from collections import Counter, deque

from app.risk.config import DEFAULT_SPECS, RISK_ENGINE_VERSION, Costs, InstrumentSpec, RiskConfig
from app.risk.killswitch import KillSwitch
from app.risk.money import ZERO, D, RiskInputError, num, s
from app.risk.monitors import RiskMonitor
from app.risk.portfolio import PortfolioState
from app.risk.sizing import BUY, SELL, size_position
from app.risk.stops import round_stop, stop_from_view, validate_stop
from app.risk.targets import (gross_rr, net_rr, plan_take_profits, round_target_toward, rr_ladder, rr_target_price,
                              validate_target)
from app.signals.interfaces import RiskDecision

MANUAL_HALT = frozenset({"portfolio_inconsistent", "invalid_account_balance", "invalid_market_data",
                         "risk_calculation_failed"})


class _Collector:
    def __init__(self) -> None:
        self.reasons: list[dict] = []
        self.checks: dict[str, dict] = {}

    def check(self, name: str, issues) -> bool:
        issues = list(issues)
        self.checks[name] = {"passed": not issues, "issues": [{"code": c, "detail": d} for c, d in issues]}
        for c, d in issues:
            self.add(c, d)
        return not issues

    def add(self, code: str, detail: str) -> None:
        if not any(r["code"] == code and r["detail"] == detail for r in self.reasons):
            self.reasons.append({"code": code, "detail": detail})

    @property
    def codes(self) -> list[str]:
        return [r["code"] for r in self.reasons]


class RiskEngine:
    """Implements ``app.signals.interfaces.RiskValidator``."""

    def __init__(self, config: RiskConfig | None = None, *, kill_switch: KillSwitch | None = None,
                 monitor: RiskMonitor | None = None, specs: dict[str, InstrumentSpec] | None = None) -> None:
        self.config = config or RiskConfig()
        self.kill_switch = kill_switch if kill_switch is not None else KillSwitch()     # DISABLED
        self.monitor = monitor or RiskMonitor(self.config)
        self.specs = dict(specs or DEFAULT_SPECS)
        self.costs = Costs.from_config(self.config)
        self.name = f"{RISK_ENGINE_VERSION}#{self.config.id}"
        self.recent: deque = deque(maxlen=self.config.recent_decisions)

    # ------------------------------------------------------ account events
    def on_equity(self, account: PortfolioState, now_ms: int) -> list[dict]:
        """Valuation update from the account owner. Applies halts; returns active breaches."""
        now = int(now_ms)
        issues = account.check(self.specs)
        if issues:
            for code, detail in issues:
                self._halt(code, detail, now)
            return [{"code": c, "detail": d} for c, d in issues]
        try:
            self.monitor.observe_equity(account.equity, now)
        except RiskInputError as exc:
            self._halt(exc.code, exc.detail, now)
            return [{"code": exc.code, "detail": exc.detail}]
        breaches = self.monitor.breaches(account.equity, now)
        for b in breaches:
            if b["halt"]:
                self.kill_switch.halt(b["code"], b["detail"], now, b["release_at"])
        return breaches

    def on_trade_closed(self, pnl, closed_at_ms: int) -> None:
        self.monitor.record_trade(pnl, closed_at_ms)

    def _halt(self, code: str, detail: str, now: int) -> None:
        halt_code = code if code in MANUAL_HALT else "portfolio_inconsistent"
        self.kill_switch.halt(halt_code, detail, now)

    # ------------------------------------------------------------ evaluate
    def evaluate(self, signal, *, account: PortfolioState, now_ms: int, market_price, market_ts: int | None = None,
                 atr=None, view=None) -> RiskDecision:
        now = int(now_ms)
        col, plan = _Collector(), {}
        try:
            self._evaluate(signal, account, now, market_price, market_ts, atr, view, col, plan)
        except RiskInputError as exc:
            col.add(exc.code, exc.detail)
            if exc.code in MANUAL_HALT:
                self._halt(exc.code, exc.detail, now)
        except Exception as exc:                       # fail closed on anything unexpected
            col.add("risk_calculation_failed", f"{type(exc).__name__}: {exc}")
            self._halt("risk_calculation_failed", f"{type(exc).__name__}: {exc}", now)
        blocked = self.kill_switch.blocking_reason(now)
        if blocked:
            col.checks["kill_switch"] = {"passed": False, "state": self.kill_switch.state,
                                         "issues": [{"code": blocked[0], "detail": blocked[1]}]}
            col.reasons.insert(0, {"code": blocked[0], "detail": blocked[1]})
        else:
            col.checks["kill_switch"] = {"passed": True, "state": self.kill_switch.state, "issues": []}

        approved = not col.reasons and "_stop" in plan
        size = plan.get("_size")
        decision = RiskDecision(
            signal_id=getattr(signal, "signal_id", None), signal_hash=getattr(signal, "content_hash", None),
            approved=approved, validator=self.name, decided_at_ms=now, reasons=tuple(col.reasons),
            quantity=float(size.quantity) if approved else None,
            risk_amount=float(size.max_expected_loss) if approved else None,
            checks=col.checks,
            stop_loss=float(plan["_stop"]) if approved else None,
            take_profit=float(plan["_target"]) if approved else None,
            plan={k: v for k, v in plan.items() if not k.startswith("_")})
        self.recent.append({"at": now, "signal_id": decision.signal_id, "approved": approved,
                            "codes": col.codes})
        return decision

    def _evaluate(self, signal, account, now, market_price, market_ts, atr, view, col: _Collector, plan) -> None:
        c, costs = self.config, self.costs

        # R1 account
        if not isinstance(account, PortfolioState):
            raise RiskInputError("portfolio_inconsistent", f"account must be a PortfolioState, got {type(account).__name__}")
        issues = account.check(self.specs)
        if issues:
            col.check("account", issues)
            for code, detail in issues:
                self._halt(code, detail, now)
            return
        equity = account.equity
        col.check("account", [])

        # R2 market data
        market_issues = []
        try:
            price = D(market_price, "market price")
            if price <= 0:
                market_issues.append(("invalid_market_data", f"market price must be > 0, got {price}"))
        except RiskInputError as exc:
            price = None
            market_issues.append(("invalid_market_data", exc.detail))
        if market_ts is None:
            col.check("market_data_timestamp", [("market_data_timestamp_missing",
                                                 "the market price has no timestamp: freshness cannot be verified")])
        elif int(market_ts) > now:
            market_issues.append(("invalid_market_data", f"market data time {market_ts} is after now {now}"))
        elif now - int(market_ts) > c.max_price_age_ms:
            market_issues.append(("invalid_market_data",
                                  f"market price is {(now - int(market_ts)) / 60000:.1f} min old "
                                  f"(max {c.max_price_age_ms / 60000:g})"))
        if not col.check("market_data", market_issues):
            self._halt("invalid_market_data", market_issues[0][1], now)
            return

        # R3 signal (read as data; independent of the signal engine's rules)
        side = getattr(signal, "direction", None)
        sig_issues = []
        if side not in (BUY, SELL):
            col.check("signal", [("not_actionable", f"{side} is not a BUY/SELL signal")])
            return
        spec = self.specs.get(signal.symbol)
        if getattr(signal, "executable", False):
            sig_issues.append(("invalid_signal", "signals must never be marked executable"))
        if spec is None:
            col.check("signal", sig_issues + [("unsupported_symbol", f"no instrument spec for {signal.symbol}")])
            return
        if side == SELL and not spec.allow_short:
            sig_issues.append(("short_not_allowed", f"{signal.symbol}: short selling is disabled"))
        if now < signal.signal_ts:
            sig_issues.append(("signal_from_future", f"signal time {signal.signal_ts} is after now {now}"))
        if signal.valid_until_ts is None or now > signal.valid_until_ts:
            sig_issues.append(("signal_expired", f"valid until {signal.valid_until_ts}, now {now}"))
        ref = D(signal.entry_reference, "entry reference")
        if ref <= 0:
            sig_issues.append(("invalid_signal", f"entry reference {ref} must be > 0"))
        elif abs(price - ref) / ref > c.max_entry_deviation_pct:
            sig_issues.append(("entry_price_deviation", f"market {price} is {abs(price - ref) / ref:.3%} from the "
                                                        f"signal entry {ref} (max {c.max_entry_deviation_pct:.2%})"))
        col.check("signal", sig_issues)

        # R4 account limits (drawdown, daily loss, streak, cooldown)
        self.monitor.observe_equity(equity, now)
        limit_issues = []
        for b in self.monitor.breaches(equity, now):
            limit_issues.append((b["code"], b["detail"]))
            if b["halt"]:
                self.kill_switch.halt(b["code"], b["detail"], now, b["release_at"])
        col.check("account_limits", limit_issues)

        # R6 portfolio composition
        port = []
        if len(account.positions) >= c.max_open_positions:
            port.append(("max_positions_reached", f"{len(account.positions)} open positions (max {c.max_open_positions})"))
        opposite = [p.position_id for p in account.positions_in(signal.symbol) if p.side != side]
        if opposite:
            port.append(("conflicting_position", f"open opposite position(s) in {signal.symbol}: {opposite}"))
        col.check("portfolio", port)

        # R7 stop
        atr_value, atr_source = (atr, "market") if atr is not None else \
            ((signal.smc_context or {}).get("atr"), "signal smc_context")
        if c.stop_method == "signal":
            if signal.stop_loss is None:
                col.check("stop_loss", [("missing_stop_loss", "the signal has no stop loss: no position without one")])
                return
            raw = D(signal.stop_loss, "signal stop")
            stop = round_stop(side, raw, spec.tick_size) if raw > 0 else raw
            stop_info = {"method": "signal", "raw_price": s(raw), "price": s(stop)}
        else:
            lvl = stop_from_view(c.stop_method, side, price, view, c, spec.tick_size, atr=atr_value)
            stop, stop_info = lvl.price, lvl.to_dict()
        stop_info.update(atr=s(D(atr_value, "atr")) if atr_value is not None else None, atr_source=atr_source)
        plan["stop"] = stop_info
        if not col.check("stop_loss", validate_stop(side, price, stop, c, market_price=price, atr=atr_value,
                                                          reference_entry=ref)):
            return

        # R8 target
        if c.partial_take_profits:
            target = None                                   # set from the ladder after sizing
        elif c.take_profit_mode == "signal":
            if signal.take_profit is None:
                col.check("take_profit", [("invalid_take_profit", "the signal has no take-profit level")])
                return
            target = round_target_toward(side, D(signal.take_profit, "signal target"), spec.tick_size)
        else:
            target = rr_target_price(side, price, stop, c.rr_target, costs, spec.tick_size)
        plan["rr_research_ladder"] = rr_ladder(side, price, stop, c.rr_research_set, costs, spec.tick_size)
        if target is not None:
            plan["target"] = {"mode": c.take_profit_mode, "price": s(target)}
            if not col.check("take_profit", validate_target(side, price, stop, target, costs, c.min_net_rr)):
                return

        # R9 size
        budget = equity * c.risk_per_trade_pct
        rooms = {"risk_per_trade": budget,
                 "open_risk": equity * c.max_total_open_risk_pct - account.open_risk(costs)}
        at_risk = account.risk_from_marks(costs)
        floor = self.monitor.daily_floor()
        if floor is not None:
            rooms["daily_loss"] = equity - floor - at_risk
        dd_floor = self.monitor.drawdown_floor()
        if dd_floor is not None:
            rooms["drawdown"] = equity - dd_floor - at_risk
        room_codes = {"open_risk": "max_open_risk_reached", "daily_loss": "daily_loss_room_exhausted",
                      "drawdown": "drawdown_room_exhausted"}
        notional_rooms = {
            "symbol_exposure": equity * c.max_symbol_exposure_pct - account.exposure(signal.symbol),
            "gross_exposure": equity * c.max_gross_exposure_pct - account.exposure(),
            "available_balance": account.available_balance,
        }
        notional_codes = {"symbol_exposure": "symbol_exposure_limit", "gross_exposure": "gross_exposure_limit",
                          "available_balance": "insufficient_balance"}
        plan["budget"] = {"equity": s(equity), "rooms": {k: s(v) for k, v in rooms.items()},
                          "notional_rooms": {k: s(v) for k, v in notional_rooms.items()},
                          "open_risk": s(account.open_risk(costs)), "risk_from_marks": s(at_risk)}
        size_issues = [(room_codes[k], f"no {k.replace('_', ' ')} room left ({v:.4f} {account.currency})")
                       for k, v in rooms.items() if k in room_codes and v <= 0]
        size_issues += [(notional_codes[k], f"no {k.replace('_', ' ')} left ({v:.4f} {account.currency})")
                        for k, v in notional_rooms.items() if v <= 0]
        if not col.check("budget", size_issues):
            return
        risk_budget = min(rooms.values())
        binding = min(rooms, key=rooms.get)
        max_notional = min(notional_rooms.values())
        size = size_position(side=side, equity=equity, entry=price, stop=stop, risk_pct=c.risk_per_trade_pct,
                             costs=costs, spec=spec, risk_budget=risk_budget, max_notional=max_notional)
        if size.max_expected_loss > risk_budget or size.quantity <= 0:
            raise RiskInputError("risk_calculation_failed", "sized position exceeds its risk budget")
        plan["size"] = {**size.to_dict(), "budget_binding": binding,
                        "notional_binding": min(notional_rooms, key=notional_rooms.get)
                        if size.limited_by == "max_notional" else None}
        plan["_size"] = size

        if c.partial_take_profits:
            levels = plan_take_profits(side, price, stop, size.quantity, c.partial_take_profits, costs, spec)
            total_gain = sum((lv.expected_net_gain for lv in levels), ZERO)
            blended = total_gain / size.max_expected_loss
            plan["take_profit_levels"] = [lv.to_dict() for lv in levels]
            target = levels[-1].price
            plan["target"] = {"mode": "partial", "price": s(target), "blended_net_rr": s(round(blended, 6))}
            if not col.check("take_profit", [] if blended >= c.min_net_rr else [
                    ("risk_reward_below_minimum", f"blended net R:R {blended:.4f} < minimum {c.min_net_rr}")]):
                return
        plan["risk_reward"] = {"gross": s(round(gross_rr(price, stop, target), 6)),
                               "net": s(round(net_rr(side, price, stop, target, costs), 6)),
                               "min_net": s(c.min_net_rr)}
        plan["_stop"], plan["_target"] = stop, target
        plan["costs"] = costs.to_dict()
        plan["config_id"] = self.config.id
        plan["entry_price"] = s(price)

    # ----------------------------------------------------------- reporting
    def rejection_counts(self) -> dict:
        return dict(Counter(code for d in self.recent for code in d["codes"]))

    def to_summary(self) -> dict:
        n = len(self.recent)
        ok = sum(1 for d in self.recent if d["approved"])
        return {"validator": self.name, "recent_decisions": n, "approved": ok, "rejected": n - ok,
                "rejection_counts": self.rejection_counts()}


def explain(decision: RiskDecision) -> str:
    if decision.approved:
        size = decision.plan.get("size", {})
        return (f"APPROVED {decision.signal_id}: qty {size.get('quantity')} risk {num(D(size.get('max_expected_loss')), 4)}"
                f" stop {decision.stop_loss} target {decision.take_profit}")
    return f"REJECTED {decision.signal_id}: " + ", ".join(r["code"] for r in decision.reasons)


__all__ = ["RiskEngine", "explain"]
