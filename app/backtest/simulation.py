"""The event-driven simulation core, shared by the backtester and the paper trader.

``Simulation.on_candle(candle, signal)`` processes ONE closed candle and the
signal decided at its close, in the fixed order documented in
``app.backtest.events``. It knows nothing about where candles and signals come
from: the backtester replays history, the paper trader feeds newly closed
live candles. Both get identical results for identical inputs (tested).

Pipeline per actionable signal (never skipped):

    Signal ──► duplicate / conflict rules ──► RiskEngine.evaluate (Phase 8) ──► RiskDecision
           ──► PaperOrderIntent.from_approval (signal re-validated, bound to the decision)
           ──► Order (pending) ──► next candle open: execution checks ──► fill / reject

Look-ahead guards: the clock only moves forward (``ChronologyError``); a
signal must be stamped exactly at the close of the candle it is processed
with; an order is never filled on the candle whose close created it.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal

from app.backtest.accounts import Fill, SimPosition, check_books, make_account
from app.backtest.config import FUNDING_HOURS_UTC, BacktestConfig
from app.backtest.events import (FUNDING, KILL_SWITCH, LIQUIDATION, MARKET_DATA, ORDER_CANCELLED, ORDER_FILLED,
                                 ORDER_REJECTED, ORDER_SUBMITTED, PORTFOLIO_UPDATE, POSITION_UPDATE, RISK_DECISION,
                                 SIGNAL, STOP_LOSS, TAKE_PROFIT, CANDLE, ChronologyError, EventLog)
from app.backtest.execution import (OPPOSITE, Candle, entry_block, exit_hits, limit_fill, liquidity_cap,
                                    market_exit_price, slip)
from app.risk.config import DEFAULT_SPECS, InstrumentSpec
from app.risk.engine import RiskEngine
from app.risk.money import ZERO, D, floor_to, s
from app.risk.sizing import BUY, SELL
from app.signals.interfaces import ExecutionBlocked, PaperOrderIntent
from app.signals.validation import SignalValidator

HOUR_MS = 3_600_000


@dataclass
class Order:
    order_id: str
    kind: str                         # entry | exit
    symbol: str
    side: str                         # order side: BUY | SELL
    quantity: Decimal
    submitted_ts: int
    order_type: str = "market"        # market | limit
    limit_price: Decimal | None = None
    valid_until: int | None = None
    stop_loss: Decimal | None = None
    targets: list = field(default_factory=list)       # entry: [{"price", "quantity"}]
    entry_reference: Decimal | None = None
    planned_risk: Decimal = ZERO
    max_holding_bars: int | None = None
    max_fill_qty: Decimal | None = None               # liquidity cap from the previous candle's volume
    position_id: str | None = None                    # exit orders
    reason: str = ""
    meta: dict = field(default_factory=dict)

    def to_state(self) -> dict:
        return {"order_id": self.order_id, "kind": self.kind, "symbol": self.symbol, "side": self.side,
                "quantity": s(self.quantity), "submitted_ts": self.submitted_ts, "order_type": self.order_type,
                "limit_price": s(self.limit_price), "valid_until": self.valid_until, "stop_loss": s(self.stop_loss),
                "targets": [{"price": s(t["price"]), "quantity": s(t["quantity"])} for t in self.targets],
                "entry_reference": s(self.entry_reference), "planned_risk": s(self.planned_risk),
                "max_holding_bars": self.max_holding_bars, "max_fill_qty": s(self.max_fill_qty),
                "position_id": self.position_id, "reason": self.reason, "meta": self.meta}

    @classmethod
    def from_state(cls, d: dict) -> Order:
        opt = (lambda v: None if v is None else D(v))
        return cls(order_id=d["order_id"], kind=d["kind"], symbol=d["symbol"], side=d["side"],
                   quantity=D(d["quantity"]), submitted_ts=d["submitted_ts"], order_type=d["order_type"],
                   limit_price=opt(d["limit_price"]), valid_until=d["valid_until"], stop_loss=opt(d["stop_loss"]),
                   targets=[{"price": D(t["price"]), "quantity": D(t["quantity"])} for t in d["targets"]],
                   entry_reference=opt(d["entry_reference"]), planned_risk=D(d["planned_risk"]),
                   max_holding_bars=d["max_holding_bars"], max_fill_qty=opt(d["max_fill_qty"]),
                   position_id=d["position_id"], reason=d["reason"], meta=d["meta"])


def signal_meta(signal, strategy: str) -> dict:
    """Provenance kept with every order, position and trade."""
    model = signal.model or {}
    return {"strategy": strategy, "signal_id": signal.signal_id, "signal_hash": signal.content_hash,
            "signal_ts": signal.signal_ts, "direction": signal.direction,
            "signal_engine": signal.engine_version, "signal_config_id": signal.config_id,
            "feature_schema_id": signal.feature_schema_id, "setup": (signal.setup or {}).get("key"),
            "model_id": model.get("model_id"), "model_version": model.get("model_version"),
            "model_status": model.get("status"), "ml_mode": model.get("mode"),
            "confidence": (signal.confidence or {}).get("level")}


class Simulation:
    def __init__(self, config: BacktestConfig, risk_engine: RiskEngine, *, strategy: str = "strategy",
                 spec: InstrumentSpec | None = None, log: EventLog | None = None,
                 signal_validator: SignalValidator | None = None, record_curve: bool = True) -> None:
        self.config = config
        self.risk = risk_engine
        self.strategy = strategy
        self.spec = spec or DEFAULT_SPECS[config.symbol]
        self.log = log or EventLog()
        self.validator = signal_validator or SignalValidator()
        self.account = make_account(config)
        self.pending: list[Order] = []
        self.last_candle: Candle | None = None
        self.peak_equity = config.initial_balance
        self.record_curve = record_curve
        self.curve: list[tuple] = []          # (close_ts, equity, balance, exposure, drawdown, open positions)
        self.closed_trades: list[dict] = []
        self.order_ids: set[str] = set()      # every order id ever submitted (duplicate prevention)
        self.stats: Counter = Counter()
        self.rejections: Counter = Counter()
        self.risk_rejections: Counter = Counter()
        self.first_rejection: dict[str, int] = {}     # reason code -> first time it rejected a signal
        self.finished = False
        self.max_holding_bars: int | None = None     # set by the strategy (e.g. the ML label horizon)

    # ================================================================ helpers
    @property
    def now(self) -> int | None:
        return None if self.last_candle is None else self.last_candle.close_ts

    def marks(self) -> dict:
        return {} if self.last_candle is None else {self.config.symbol: self.last_candle.close}

    def equity(self) -> Decimal:
        return self.account.equity(self.marks()) if self.last_candle else self.account.equity({})

    def _ks_state(self) -> str:
        return self.risk.kill_switch.state

    def _ks_event(self, before: str, ts: int, why: str) -> None:
        after = self._ks_state()
        if after != before:
            self.log.emit(ts, KILL_SWITCH, state=after, previous=before, trigger=why,
                          halts=sorted(self.risk.kill_switch.halts))

    # ============================================================ main entry
    def on_candle(self, candle: Candle, signal=None, *, atr=None) -> None:
        if self.finished:
            raise ChronologyError("simulation already finished")
        if candle.close_ts <= candle.open_ts:
            raise ChronologyError(f"candle close {candle.close_ts} <= open {candle.open_ts}")
        if self.last_candle is not None and candle.open_ts < self.last_candle.close_ts:
            raise ChronologyError(f"candle {candle.open_ts} opens before the previous close {self.last_candle.close_ts}")
        if signal is not None and signal.signal_ts != candle.close_ts:
            raise ChronologyError(f"signal {signal.signal_id} is stamped {signal.signal_ts}, not at the close "
                                  f"{candle.close_ts} of the candle it is processed with")
        prev_volume = self.last_candle.volume if self.last_candle is not None else None
        t = candle.open_ts
        self.log.emit(t, MARKET_DATA, symbol=self.config.symbol, open=s(candle.open), open_ts=t)

        self._fill_pending_at_open(candle, prev_volume)
        if self.config.is_futures and (t % HOUR_MS == 0) and (t // HOUR_MS) % 24 in FUNDING_HOURS_UTC:
            for pos in list(self.account.positions.values()):
                amount = self.account.pay_funding(pos, candle.open)
                self.log.emit(t, FUNDING, position_id=pos.position_id, amount=s(amount),
                              rate=s(self.config.funding_rate_8h), mark=s(candle.open))
        self._check_exits(candle)
        self._fill_limits_intrabar(candle)
        self._close(candle, signal, atr)

    def _fill_pending_at_open(self, candle: Candle, prev_volume) -> None:
        keep = []
        for order in self.pending:
            if order.submitted_ts > candle.open_ts:
                raise ChronologyError(f"order {order.order_id} submitted at {order.submitted_ts} cannot fill at "
                                      f"{candle.open_ts}")
            if order.kind == "exit":
                self._fill_exit(order, candle)
            elif order.order_type == "market":
                self._fill_entry(order, candle, candle.open, slip(order.side, candle.open, self.config.entry_slippage),
                                 at_open=True)
            else:
                if order.valid_until is not None and candle.open_ts > order.valid_until:
                    self.log.emit(candle.open_ts, ORDER_CANCELLED, order_id=order.order_id, code="limit_expired",
                                  detail=f"not filled by {order.valid_until}")
                    self.stats["limit_expired"] += 1
                    continue
                hit = limit_fill(order.side, order.limit_price, candle, self.spec.tick_size)
                if hit and hit[1]:
                    self._fill_entry(order, candle, hit[0], hit[0], at_open=True)
                else:
                    keep.append(order)
        self.pending = keep

    def _fill_limits_intrabar(self, candle: Candle) -> None:
        keep = []
        for order in self.pending:
            hit = limit_fill(order.side, order.limit_price, candle, self.spec.tick_size) \
                if order.kind == "entry" and order.order_type == "limit" else None
            if hit and not hit[1]:
                pos = self._fill_entry(order, candle, hit[0], hit[0], at_open=False)
                if pos is not None:      # filled inside the candle: may be stopped (worst case), cannot take profit
                    self._exits_for(pos, candle, allow_targets=False)
            else:
                keep.append(order)
        self.pending = keep

    # ================================================================ entries
    def _reject(self, order: Order, ts: int, code: str, detail: str) -> None:
        self.rejections[code] += 1
        self.log.emit(ts, ORDER_REJECTED, order_id=order.order_id, code=code, detail=detail,
                      signal_id=order.meta.get("signal_id"))

    def _fill_entry(self, order: Order, candle: Candle, market_price: Decimal, price: Decimal, *, at_open: bool):
        ts = candle.open_ts if at_open else candle.close_ts
        side = order.side
        first_target = order.targets[0]["price"] if order.targets else None
        if order.order_type == "market":
            block = entry_block(side, market_price, stop=order.stop_loss, first_target=first_target,
                                entry_reference=order.entry_reference,
                                max_deviation=self.risk.config.max_entry_deviation_pct,
                                valid_until=order.valid_until, now=ts)
            if block:
                self._reject(order, ts, *block)
                return None
        qty = order.quantity
        if order.max_fill_qty is not None and qty > order.max_fill_qty:
            qty = order.max_fill_qty
            self.stats["partial_fills"] += 1
        if qty < self.spec.min_qty or qty * price < self.spec.min_notional:
            self._reject(order, ts, "insufficient_liquidity",
                         f"fillable {qty} (cap {order.max_fill_qty}) is below the instrument minimum")
            return None
        fill = Fill(side, qty, market_price, price, qty * price * self.config.fee_rate, ts)
        if self.config.is_futures:
            liq = self.account.liquidation_price(side, price)
            if (side == BUY and order.stop_loss <= liq) or (side == SELL and order.stop_loss >= liq):
                self._reject(order, ts, "stop_beyond_liquidation",
                             f"stop {order.stop_loss} is beyond the liquidation price {liq:.4f}")
                return None
            ok, why = self.account.can_open(side, qty, price, self.marks() or {self.config.symbol: market_price})
        else:
            ok, why = self.account.can_open(side, qty, price)
        if not ok:
            self._reject(order, ts, "insufficient_balance_at_fill", why)
            return None
        frac = qty / order.quantity
        targets = _scale_targets(order.targets, qty, self.spec.step_size)
        pos = SimPosition(position_id=f"pos:{order.order_id[4:]}", symbol=order.symbol, side=side, quantity=qty,
                          initial_quantity=qty, entry_price=price, entry_market_price=market_price,
                          stop_loss=order.stop_loss, targets=targets, opened_at_ms=ts,
                          planned_risk=order.planned_risk * frac, max_holding_bars=order.max_holding_bars,
                          meta={**order.meta, "order_id": order.order_id, "fill_ratio": s(frac)})
        if self.config.is_futures:
            self.account.open(pos, fill, self.marks() or {self.config.symbol: market_price})
        else:
            self.account.open(pos, fill)
        self.stats["entries"] += 1
        self.log.emit(ts, ORDER_FILLED, order_id=order.order_id, kind="entry", position_id=pos.position_id,
                      intrabar=not at_open, **fill.to_dict(), requested=s(order.quantity),
                      partial=qty < order.quantity, liquidation_price=s(pos.liquidation_price))
        self.log.emit(ts, POSITION_UPDATE, position_id=pos.position_id, status="opened", side=side, quantity=s(qty),
                      entry_price=s(price), stop_loss=s(pos.stop_loss),
                      targets=[s(t["price"]) for t in pos.targets])
        return pos

    # ================================================================== exits
    def _check_exits(self, candle: Candle) -> None:
        """Gap exits (at the open) of every position first, then exits inside the candle: chronological."""
        plans = [(pos, exit_hits(pos.side, pos.quantity, pos.stop_loss, pos.targets, pos.liquidation_price, candle,
                                 self.config, self.spec.tick_size)) for pos in list(self.account.positions.values())]
        for at_open in (True, False):
            for pos, hits in plans:
                self._apply_hits(pos, [h for h in hits if h.at_open == at_open], candle)

    def _exits_for(self, pos: SimPosition, candle: Candle, *, allow_targets: bool) -> None:
        self._apply_hits(pos, exit_hits(pos.side, pos.quantity, pos.stop_loss, pos.targets, pos.liquidation_price,
                                        candle, self.config, self.spec.tick_size, allow_targets=allow_targets), candle)

    def _apply_hits(self, pos: SimPosition, hits: list, candle: Candle) -> None:
        done_targets = set()
        for hit in hits:
            if pos.quantity == 0:
                return
            ts = candle.open_ts if hit.at_open else candle.close_ts
            if hit.ambiguous:
                self.stats["ambiguous_stop_and_target"] += 1
            if hit.at_open and hit.kind == "stop_loss":
                self.stats["stop_gaps"] += 1
            if hit.kind == "liquidation":
                part = self.account.liquidate(pos, hit.market_price, ts)
                self.stats["liquidations"] += 1
                self.log.emit(ts, LIQUIDATION, position_id=pos.position_id, intrabar=not hit.at_open, **part)
            else:
                fill = Fill(OPPOSITE[pos.side], hit.quantity, hit.market_price, hit.price,
                            hit.quantity * hit.price * self.config.fee_rate, ts)
                part = self.account.reduce(pos, fill, hit.kind, at_open=hit.at_open, ambiguous=hit.ambiguous)
                if hit.kind == "take_profit":
                    done_targets.add(hit.target_index)
                self.stats[hit.kind] += 1
                self.log.emit(ts, STOP_LOSS if hit.kind == "stop_loss" else TAKE_PROFIT, position_id=pos.position_id,
                              intrabar=not hit.at_open, gap=hit.at_open and hit.kind == "stop_loss", **part)
            if pos.quantity == 0:
                self._finish_trade(pos, ts)
                return
        if done_targets:
            pos.targets = [t for i, t in enumerate(pos.targets) if i not in done_targets]

    def _fill_exit(self, order: Order, candle: Candle) -> None:
        pos = self.account.positions.get(order.position_id)
        if pos is None:
            self.log.emit(candle.open_ts, ORDER_CANCELLED, order_id=order.order_id, code="position_already_closed",
                          detail=f"{order.position_id} closed before the exit order could fill")
            return
        price = market_exit_price(pos.side, candle.open, self.config)
        fill = Fill(OPPOSITE[pos.side], pos.quantity, candle.open, price,
                    pos.quantity * price * self.config.fee_rate, candle.open_ts)
        part = self.account.reduce(pos, fill, order.reason)
        self.log.emit(candle.open_ts, ORDER_FILLED, order_id=order.order_id, kind="exit",
                      position_id=pos.position_id, reason=order.reason, **{k: v for k, v in part.items() if k != "reason"})
        self._finish_trade(pos, candle.open_ts)

    def _finish_trade(self, pos: SimPosition, ts: int) -> None:
        trade = self.account.close_trade(pos, ts)
        self.closed_trades.append(trade)
        before = self._ks_state()
        self.risk.on_trade_closed(D(trade["net_pnl"]), ts)
        self.log.emit(ts, POSITION_UPDATE, position_id=pos.position_id, status="closed", net_pnl=trade["net_pnl"],
                      r_multiple=trade["r_multiple"], exit_reasons=trade["exit_reasons"])
        self._ks_event(before, ts, "trade_closed")

    def _submit_exit(self, pos: SimPosition, ts: int, reason: str) -> None:
        if pos.exit_pending:
            return
        order = Order(order_id=f"ord:exit:{pos.position_id[4:]}:{reason}", kind="exit", symbol=pos.symbol,
                      side=OPPOSITE[pos.side], quantity=pos.quantity, submitted_ts=ts, position_id=pos.position_id,
                      reason=reason, meta={"position_id": pos.position_id})
        if order.order_id in self.order_ids:
            return
        pos.exit_pending = True
        self.order_ids.add(order.order_id)
        self.pending.append(order)
        self.log.emit(ts, ORDER_SUBMITTED, order_id=order.order_id, kind="exit", side=order.side,
                      quantity=s(order.quantity), reason=reason, position_id=pos.position_id)

    # ============================================================ candle close
    def _close(self, candle: Candle, signal, atr) -> None:
        ts = candle.close_ts
        self.last_candle = candle
        marks = self.marks()
        for pos in self.account.positions.values():
            pos.bars_held += 1
        for pos in list(self.account.positions.values()):
            if pos.max_holding_bars is not None and pos.bars_held >= pos.max_holding_bars:
                self._submit_exit(pos, ts, "time_exit")

        equity = self.account.equity(marks)
        self.peak_equity = max(self.peak_equity, equity)
        dd = (self.peak_equity - equity) / self.peak_equity
        exposure = self.account.exposure(marks)
        balance = self.account.cash if self.account.mode == "spot" else self.account.wallet
        self.log.emit(ts, CANDLE, open_ts=candle.open_ts, close=s(candle.close), high=s(candle.high),
                      low=s(candle.low))
        self.log.emit(ts, PORTFOLIO_UPDATE, equity=s(equity), balance=s(balance), exposure=s(exposure),
                      drawdown=s(dd), open_positions=len(self.account.positions),
                      unrealized=s(self.account.unrealized(marks)))
        if self.record_curve:
            self.curve.append((ts, equity, balance, exposure, dd, len(self.account.positions)))
        issues = check_books(self.account, marks)
        if issues:
            raise RuntimeError(f"books inconsistent at {ts}: {issues}")

        before = self._ks_state()
        self.risk.on_equity(self.account.risk_view(marks, ts), ts)
        self._ks_event(before, ts, "equity_update")

        if signal is not None:
            self.stats["decisions"] += 1
            if signal.direction in (BUY, SELL):
                self._on_signal(signal, candle, atr)

    def _on_signal(self, signal, candle: Candle, atr) -> None:
        ts, cfg = candle.close_ts, self.config
        side = signal.direction
        sym = signal.symbol
        self.stats["signals"] += 1
        opposite = [p for p in self.account.open_positions(sym) if p.side == OPPOSITE[side]]
        base = {"signal_id": signal.signal_id, "direction": side, "entry_reference": signal.entry_reference,
                "stop_loss": signal.stop_loss, "take_profit": signal.take_profit, "strategy": self.strategy}
        if opposite and cfg.opposite_signal_action == "close":
            self.log.emit(ts, SIGNAL, **base, action="close_opposite",
                          positions=[p.position_id for p in opposite])
            for p in opposite:
                self._submit_exit(p, ts, "opposite_signal")
            return
        if not cfg.is_futures and side == SELL:
            self.log.emit(ts, SIGNAL, **base, action="ignored", reason="spot_no_short",
                          detail="spot mode: a SELL only closes an existing long; there is none")
            self.stats["spot_sell_ignored"] += 1
            return
        same = [p for p in self.account.open_positions(sym)] + [o for o in self.pending
                                                                 if o.kind == "entry" and o.symbol == sym]
        if len(same) >= cfg.max_positions_per_symbol:
            self.log.emit(ts, SIGNAL, **base, action="ignored", reason="duplicate_position",
                          detail=f"{len(same)} open/pending position(s) in {sym} "
                                 f"(max {cfg.max_positions_per_symbol})")
            self.stats["duplicate_position"] += 1
            return
        order_id = f"ord:{signal.signal_id}"
        if order_id in self.order_ids:
            self.log.emit(ts, SIGNAL, **base, action="ignored", reason="duplicate_order",
                          detail=f"an order for {signal.signal_id} was already submitted")
            self.stats["duplicate_order"] += 1
            return
        self.log.emit(ts, SIGNAL, **base, action="risk_validation")

        before = self._ks_state()
        decision = self.risk.evaluate(signal, account=self.account.risk_view(self.marks(), ts), now_ms=ts,
                                      market_price=candle.close, market_ts=ts, atr=atr)
        self._ks_event(before, ts, "risk_evaluation")
        self.log.emit(ts, RISK_DECISION, signal_id=signal.signal_id, approved=decision.approved,
                      validator=decision.validator, reasons=[r["code"] for r in decision.reasons],
                      quantity=(decision.plan.get("size") or {}).get("quantity") if decision.approved else None,
                      stop_loss=decision.stop_loss, take_profit=decision.take_profit,
                      max_expected_loss=(decision.plan.get("size") or {}).get("max_expected_loss"))
        if not decision.approved:
            self.stats["risk_rejected"] += 1
            self.risk_rejections.update(r["code"] for r in decision.reasons)
            rooms = (decision.plan.get("budget") or {}).get("rooms") or {}
            if "position_below_minimum" in [r["code"] for r in decision.reasons] and rooms:
                binding = min(rooms, key=lambda k: D(rooms[k]))
                self.risk_rejections[f"position_below_minimum:{binding}_room"] += 1
            for r in decision.reasons:
                self.first_rejection.setdefault(r["code"], ts)
            return
        try:
            PaperOrderIntent.from_approval(signal, decision, now_ms=ts, market_price=float(candle.close),
                                           validator=self.validator)
        except ExecutionBlocked as exc:
            self.stats["execution_blocked"] += 1
            self.rejections["execution_blocked"] += 1
            self.log.emit(ts, ORDER_REJECTED, order_id=order_id, code="execution_blocked", detail=str(exc),
                          signal_id=signal.signal_id)
            return
        self.stats["risk_approved"] += 1
        plan = decision.plan
        qty = D(plan["size"]["quantity"])
        levels = plan.get("take_profit_levels")
        targets = ([{"price": D(lv["price"]), "quantity": D(lv["quantity"])} for lv in levels] if levels else
                   [{"price": D(plan["target"]["price"]), "quantity": qty}])
        order = Order(order_id=order_id, kind="entry", symbol=sym, side=side, quantity=qty, submitted_ts=ts,
                      order_type=cfg.entry_order_type,
                      limit_price=D(signal.entry_reference) if cfg.entry_order_type == "limit" else None,
                      valid_until=signal.valid_until_ts, stop_loss=D(plan["stop"]["price"]), targets=targets,
                      entry_reference=D(signal.entry_reference), planned_risk=D(plan["size"]["max_expected_loss"]),
                      max_holding_bars=self.max_holding_bars,
                      max_fill_qty=liquidity_cap(cfg, candle.volume, self.spec.step_size),
                      meta={**signal_meta(signal, self.strategy), "risk_validator": decision.validator,
                            "risk_config_id": plan.get("config_id"), "backtest_config_id": cfg.id})
        self.order_ids.add(order_id)
        self.pending.append(order)
        self.log.emit(ts, ORDER_SUBMITTED, order_id=order_id, kind="entry", side=side, quantity=s(qty),
                      order_type=order.order_type, stop_loss=s(order.stop_loss),
                      targets=[s(t["price"]) for t in targets], fill_not_before=ts, signal_id=signal.signal_id)

    # =================================================================== end
    def finish(self, reason: str = "end_of_data") -> None:
        """Cancel pending orders; close open positions at the last close (exit costs paid)."""
        if self.finished or self.last_candle is None:
            self.finished = True
            return
        c = self.last_candle
        for order in self.pending:
            self.log.emit(c.close_ts, ORDER_CANCELLED, order_id=order.order_id, code=reason,
                          detail="simulation ended before the order could fill")
        self.pending = []
        if self.config.close_at_end:
            for pos in list(self.account.positions.values()):
                price = market_exit_price(pos.side, c.close, self.config)
                fill = Fill(OPPOSITE[pos.side], pos.quantity, c.close, price,
                            pos.quantity * price * self.config.fee_rate, c.close_ts)
                self.account.reduce(pos, fill, reason)
                self._finish_trade(pos, c.close_ts)
            equity = self.account.equity(self.marks())
            if self.record_curve and self.curve:
                ts, *_ = self.curve[-1]
                self.peak_equity = max(self.peak_equity, equity)
                balance = self.account.cash if self.account.mode == "spot" else self.account.wallet
                self.curve[-1] = (ts, equity, balance, ZERO, (self.peak_equity - equity) / self.peak_equity, 0)
        self.finished = True

    # ============================================================ persistence
    def to_state(self) -> dict:
        return {"config_id": self.config.id, "strategy": self.strategy, "account": self.account.to_state(),
                "pending": [o.to_state() for o in self.pending],
                "last_candle": self.last_candle.to_dict() if self.last_candle else None,
                "peak_equity": s(self.peak_equity), "order_ids": sorted(self.order_ids),
                "stats": dict(self.stats), "rejections": dict(self.rejections),
                "risk_rejections": dict(self.risk_rejections), "first_rejection": dict(self.first_rejection),
                "kill_switch": self.risk.kill_switch.to_dict(), "risk_monitor": self.risk.monitor.state.to_dict(),
                "event_seq": self.log.seq, "event_last_ts": self.log.last_ts,
                "max_holding_bars": self.max_holding_bars, "finished": self.finished}

    def load_state(self, d: dict) -> None:
        from app.risk.killswitch import KillSwitch
        from app.risk.monitors import RiskState
        if d["config_id"] != self.config.id:
            raise ValueError(f"state was written with backtest config {d['config_id']}, not {self.config.id}")
        self.account.load_state(d["account"])
        self.pending = [Order.from_state(o) for o in d["pending"]]
        lc = d.get("last_candle")
        self.last_candle = None if lc is None else Candle(lc["open_ts"], lc["close_ts"], D(lc["open"]), D(lc["high"]),
                                                          D(lc["low"]), D(lc["close"]), D(lc["volume"]))
        self.peak_equity = D(d["peak_equity"])
        self.order_ids = set(d["order_ids"])
        self.stats, self.rejections = Counter(d["stats"]), Counter(d["rejections"])
        self.risk_rejections = Counter(d["risk_rejections"])
        self.first_rejection = dict(d.get("first_rejection") or {})
        self.risk.kill_switch = KillSwitch.from_dict(d["kill_switch"])
        self.risk.monitor.state = RiskState.from_dict(d["risk_monitor"])
        self.log.seq, self.log.last_ts = d["event_seq"], d["event_last_ts"]
        self.max_holding_bars = d.get("max_holding_bars")
        self.finished = d.get("finished", False)


def _scale_targets(targets: list, qty: Decimal, step: Decimal) -> list:
    """Target quantities for a (possibly partial) fill: proportional, floored, remainder on the last."""
    if not targets:
        return []
    total = sum((t["quantity"] for t in targets), ZERO)
    if total == qty:
        return [dict(t) for t in targets]
    out, left = [], qty
    for i, t in enumerate(targets):
        q = left if i == len(targets) - 1 else min(left, floor_to(qty * t["quantity"] / total, step))
        left -= q
        if q > 0:
            out.append({"price": t["price"], "quantity": q})
    return out


__all__ = ["Order", "Simulation", "signal_meta"]
