"""PostgreSQL paper-trading store (opt-in; SQLite ``PaperStore`` stays the default).

Same contract as ``PaperStore``, so ``PaperTrader`` and the ``Simulation`` are unchanged:

- each processed candle is ONE transaction: simulation state, events, signal, decision, orders (and their
  status changes), fills, closed trades and the portfolio snapshot are saved together or not at all;
- ``expected_last_ts`` is checked under ``SELECT ... FOR UPDATE``: a stale or concurrent writer is refused;
- natural ids are UNIQUE per account (event seq, order id, fill id, position id); a duplicate raises
  ``StoreError`` and nothing is written. Nothing is ever overwritten silently;
- a PostgreSQL advisory lock replaces the SQLite lock file (one writer per account).

There is no exchange client here: orders and fills are simulation records.
"""

from __future__ import annotations

import hashlib
import json
import math
from contextlib import contextmanager
from decimal import Decimal

from sqlalchemy import Engine, func, insert, select, text, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.backtest.events import (LIQUIDATION, ORDER_CANCELLED, ORDER_FILLED, ORDER_REJECTED, RISK_DECISION,
                                 SIGNAL, STOP_LOSS, TAKE_PROFIT)
from app.db.models import (PaperAccount, PaperDecision, PaperEvent, PaperFill, PaperOrder, PaperState, PaperTrade,
                           PortfolioSnapshot, TradingSignal)
from app.db.session import session_scope
from app.db.timeutil import dt_to_ms, ms_to_dt, utcnow
from app.paper.store import SCHEMA_VERSION, StoreError, StoreLocked, now_iso

FILL_KINDS = (ORDER_FILLED, STOP_LOSS, TAKE_PROFIT, LIQUIDATION)


def jsonable(obj):
    """The value as SQLite stores it (``json.dumps(default=str)``), made valid for JSONB:
    NaN / Infinity (not JSON) become the strings "NaN" / "Infinity"."""
    return json.loads(json.dumps(obj, default=str), parse_constant=lambda c: c)


def _dec(value) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return Decimal(repr(value))
    return Decimal(str(value))


def _constraint(exc: IntegrityError) -> str:
    diag = getattr(getattr(exc, "orig", None), "diag", None)
    return getattr(diag, "constraint_name", None) or type(getattr(exc, "orig", exc)).__name__


def lock_key(name: str) -> int:
    """Deterministic signed 64-bit advisory-lock key for an account."""
    return int.from_bytes(hashlib.sha256(f"paper-account:{name}".encode()).digest()[:8], "big", signed=True)


class PostgresPaperStore:
    backend = "postgres"

    def __init__(self, engine: Engine, name: str) -> None:
        self.engine = engine
        self.name = name
        self._account_id: int | None = None

    def __repr__(self) -> str:
        return f"PostgresPaperStore(name={self.name!r})"

    # ------------------------------------------------------------ plumbing
    @contextmanager
    def _tx(self, read_only: bool = False):
        try:
            with session_scope(self.engine, read_only=read_only) as s:
                yield s
        except IntegrityError as exc:
            raise StoreError(f"refused by the database ({_constraint(exc)}): nothing was written") from None
        except SQLAlchemyError as exc:
            raise StoreError(f"database error ({type(exc).__name__}): nothing was written") from None

    def _id(self, s) -> int:
        if self._account_id is None:
            acc = s.scalar(select(PaperAccount.id).where(PaperAccount.name == self.name))
            if acc is None:
                raise StoreError(f"no paper account {self.name!r} in PostgreSQL: run "
                                 "`python -m app.paper init --store postgres` first")
            self._account_id = acc
        return self._account_id

    @property
    def exists(self) -> bool:
        with self._tx(read_only=True) as s:
            return s.scalar(select(PaperAccount.id).where(PaperAccount.name == self.name)) is not None

    def create(self, meta: dict, state: dict, last_close_ts: int) -> None:
        full = jsonable({**meta, "schema_version": SCHEMA_VERSION, "created_at": now_iso()})
        cfg = meta["backtest_config"]
        with self._tx() as s:
            if s.scalar(select(PaperAccount.id).where(PaperAccount.name == self.name)) is not None:
                raise StoreError(f"paper account {self.name!r} already exists in PostgreSQL: an account is never "
                                 "overwritten (choose another --name)")
            acc = s.scalar(insert(PaperAccount).values(
                name=self.name, mode=meta["mode"], strategy=meta["strategy"], symbol=meta["symbol"],
                timeframe=cfg.get("timeframe", "1h"), initial_balance=Decimal(str(cfg["initial_balance"])),
                backtest_config_id=meta["backtest_config_id"], risk_config_id=meta["risk_config_id"],
                real_orders=False, meta=full).returning(PaperAccount.id))
            s.execute(insert(PaperState).values(account_id=acc, last_close_time=ms_to_dt(last_close_ts),
                                                state=jsonable(state), updated_at=utcnow()))
        self._account_id = acc

    @contextmanager
    def exclusive(self):
        """Single writer per account: a session-level advisory lock, held for the whole step (non-blocking)."""
        con = self.engine.connect()
        try:
            got = con.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": lock_key(self.name)}).scalar()
            con.commit()
            if not got:
                raise StoreLocked(f"paper account {self.name!r} is in use by another paper-trading process")
            try:
                yield
            finally:
                con.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": lock_key(self.name)})
                con.commit()
        finally:
            con.close()

    # --------------------------------------------------------------- reads
    def meta(self) -> dict:
        with self._tx(read_only=True) as s:
            meta = s.scalar(select(PaperAccount.meta).where(PaperAccount.name == self.name))
        if meta is None:
            raise StoreError(f"no paper account {self.name!r} in PostgreSQL")
        return meta

    def load_state(self) -> tuple[int | None, dict]:
        with self._tx(read_only=True) as s:
            row = s.execute(select(PaperState.last_close_time, PaperState.state)
                            .where(PaperState.account_id == self._id(s))).one_or_none()
        if row is None:
            raise StoreError(f"paper account {self.name!r} has no state row")
        return dt_to_ms(row[0]), row[1]

    def equity_series(self) -> list[tuple[int, str]]:
        with self._tx(read_only=True) as s:
            rows = s.execute(select(PortfolioSnapshot.timestamp, PortfolioSnapshot.equity)
                             .where(PortfolioSnapshot.account_id == self._id(s))
                             .order_by(PortfolioSnapshot.timestamp)).all()
        return [(dt_to_ms(t), str(e)) for t, e in rows]

    def recent_trades(self, limit: int = 10) -> list[dict]:
        with self._tx(read_only=True) as s:
            return list(s.scalars(select(PaperTrade.data).where(PaperTrade.account_id == self._id(s))
                                  .order_by(PaperTrade.exit_time.desc(), PaperTrade.id.desc()).limit(limit)))

    def latest_decision(self) -> dict | None:
        with self._tx(read_only=True) as s:
            return s.scalar(select(PaperDecision.data).where(PaperDecision.account_id == self._id(s))
                            .order_by(PaperDecision.close_time.desc()).limit(1))

    def latest_event(self, kind: str) -> dict | None:
        with self._tx(read_only=True) as s:
            return s.scalar(select(PaperEvent.data).where(PaperEvent.account_id == self._id(s),
                                                          PaperEvent.kind == kind)
                            .order_by(PaperEvent.seq.desc()).limit(1))

    def tail_events(self, n: int) -> list[str]:
        with self._tx(read_only=True) as s:
            rows = list(s.scalars(select(PaperEvent.data).where(PaperEvent.account_id == self._id(s))
                                  .order_by(PaperEvent.seq.desc()).limit(n)))
        return [json.dumps(r) for r in reversed(rows)]

    def tail_trades(self, n: int) -> list[str]:
        return [json.dumps(r) for r in reversed(self.recent_trades(n))]

    def count(self, table: str) -> int:
        model = {"events": PaperEvent, "orders": PaperOrder, "fills": PaperFill, "trades": PaperTrade,
                 "equity": PortfolioSnapshot, "decisions": PaperDecision}[table]
        with self._tx(read_only=True) as s:
            return s.scalar(select(func.count()).select_from(model).where(model.account_id == self._id(s)))

    # -------------------------------------------------------------- writes
    def commit_candle(self, *, expected_last_ts: int | None, close_ts: int, state: dict, events: list[dict],
                      orders: list[dict], trades: list[dict], equity: tuple | None, decision: dict | None,
                      signal: dict | None = None, fail_after: str | None = None) -> None:
        with self._tx() as s:
            acc = self._id(s)
            row = s.execute(select(PaperState.last_close_time).where(PaperState.account_id == acc)
                            .with_for_update()).one_or_none()
            if row is None:
                raise StoreError(f"paper account {self.name!r} has no state row")
            if dt_to_ms(row[0]) != expected_last_ts:
                raise StoreError(f"state moved on ({dt_to_ms(row[0])} != expected {expected_last_ts}): candle "
                                 f"{close_ts} was already processed")
            meta = s.scalar(select(PaperAccount.meta).where(PaperAccount.id == acc))
            if signal is not None and signal.get("signal_id"):
                self._put_signal(s, signal, meta["strategy"])
            if events:
                s.execute(insert(PaperEvent), [{"account_id": acc, "seq": e["seq"], "event_time": ms_to_dt(e["ts"]),
                                                "kind": e["kind"], "data": jsonable(e)} for e in events])
            if fail_after == "events":
                raise RuntimeError("simulated crash after writing events")
            if decision is not None:
                s.execute(insert(PaperDecision).values(
                    account_id=acc, close_time=ms_to_dt(decision["close_ts"]), status=decision.get("status"),
                    direction=decision.get("direction"), signal_id=decision.get("signal_id"),
                    outcome=_outcome(decision, events), data=jsonable(decision)))
            for o in orders:
                s.execute(insert(PaperOrder).values(
                    account_id=acc, order_id=o["order_id"], signal_id=o.get("signal_id"),
                    position_id=o.get("position_id"), kind=o["order_kind"], symbol=meta["symbol"], side=o["side"],
                    order_type=o.get("order_type") or "market", quantity=_dec(o["quantity"]),
                    price=None, stop_loss=_dec(o.get("stop_loss")), status="submitted",
                    submitted_time=ms_to_dt(o["ts"]), data=jsonable(o)))
            for e in events:
                self._apply_event(s, acc, meta["symbol"], e)
            for t in trades:
                s.execute(insert(PaperTrade).values(
                    account_id=acc, position_id=t["position_id"], symbol=t["symbol"], side=t["side"],
                    entry_time=ms_to_dt(t["entry_ts"]), exit_time=ms_to_dt(t["exit_ts"]),
                    quantity=_dec(t["quantity"]), entry_price=_dec(t["entry_price"]),
                    avg_exit_price=_dec(t["avg_exit_price"]), fees=_dec(t["fees"]), slippage=_dec(t["slippage"]),
                    funding=_dec(t["funding"]), net_pnl=_dec(t["net_pnl"]), r_multiple=_dec(t.get("r_multiple")),
                    signal_id=(t.get("meta") or {}).get("signal_id"), data=jsonable(t)))
            if equity is not None:
                s.execute(insert(PortfolioSnapshot).values(**_snapshot(acc, equity, state, meta)))
            if fail_after == "orders":
                raise RuntimeError("simulated crash before the state update")
            s.execute(update(PaperState).where(PaperState.account_id == acc).values(
                last_close_time=ms_to_dt(close_ts), state=jsonable(state), updated_at=utcnow()))

    def _put_signal(self, s, sig: dict, strategy: str) -> None:
        """Insert a signal once. The same signal_id again must carry the same content hash (else: conflict)."""
        stored = s.execute(select(TradingSignal.content_hash).where(TradingSignal.signal_id == sig["signal_id"])
                           ).one_or_none()
        h = sig.get("content_hash")
        if stored is not None:
            if stored[0] != h:
                raise StoreError(f"signal {sig['signal_id']} is already stored with different content "
                                 f"({stored[0]} != {h}): refusing to overwrite")
            return
        model = sig.get("model") or {}
        s.execute(insert(TradingSignal).values(
            signal_id=sig["signal_id"], content_hash=h, symbol=sig["symbol"], timeframe=sig["timeframe"],
            direction=sig["direction"], signal_time=ms_to_dt(sig["signal_ts"]),
            valid_until=ms_to_dt(sig.get("valid_until_ts")), confidence=(sig.get("confidence") or {}).get("level"),
            entry_price=_dec(sig.get("entry_reference")), stop_loss=_dec(sig.get("stop_loss")),
            take_profit=_dec(sig.get("take_profit")), risk_reward=_dec(sig.get("risk_reward")),
            risk_reward_net=_dec(sig.get("risk_reward_net")), strategy=strategy,
            status="hold" if sig["direction"] == "HOLD" else "actionable",
            engine_version=sig.get("engine_version"), config_id=sig.get("config_id"),
            feature_schema_id=sig.get("feature_schema_id"), model_id=model.get("model_id"),
            evidence=jsonable(sig)))

    def _apply_event(self, s, acc: int, symbol: str, e: dict) -> None:
        kind = e["kind"]
        if kind in (ORDER_FILLED, ORDER_REJECTED, ORDER_CANCELLED):
            new = {ORDER_FILLED: "partially_filled" if e.get("partial") else "filled",
                   ORDER_REJECTED: "rejected", ORDER_CANCELLED: "cancelled"}[kind]
            res = s.execute(update(PaperOrder)
                            .where(PaperOrder.account_id == acc, PaperOrder.order_id == e["order_id"],
                                   PaperOrder.status == "submitted")
                            .values(status=new, status_code=e.get("code"), updated_at=utcnow()))
            if res.rowcount != 1 and not (kind == ORDER_REJECTED and e.get("code") == "execution_blocked"):
                raise StoreError(f"order {e['order_id']}: no submitted order to mark {new} (event {e['seq']})")
        if kind in FILL_KINDS:
            s.execute(insert(PaperFill).values(
                account_id=acc, fill_id=f"fill:{self.name}:{e['seq']}", event_seq=e["seq"],
                order_id=e.get("order_id") if kind == ORDER_FILLED else None, position_id=e["position_id"],
                reason=("entry" if e.get("order_kind") == "entry" else e.get("reason")) if kind == ORDER_FILLED
                else kind,
                symbol=symbol, side=e["side"], quantity=_dec(e["quantity"]), market_price=_dec(e["market_price"]),
                fill_price=_dec(e["price"]), fee=_dec(e["fee"]), slippage=_dec(e["slippage_cost"]),
                intrabar=bool(e.get("intrabar", False)), filled_at=ms_to_dt(e["fill_ts"])))

    def update_state(self, mutate, *, reason: str) -> dict:
        with self._tx() as s:
            acc = self._id(s)
            row = s.execute(select(PaperState.state).where(PaperState.account_id == acc).with_for_update()).one()
            state = row[0]
            mutate(state)
            s.execute(update(PaperState).where(PaperState.account_id == acc)
                      .values(state=jsonable(state), updated_at=utcnow()))
            return state

    def set_health(self, data: dict) -> None:
        with self._tx() as s:
            s.execute(update(PaperState).where(PaperState.account_id == self._id(s))
                      .values(health=jsonable(data), health_updated_at=utcnow()))

    def health(self) -> dict | None:
        with self._tx(read_only=True) as s:
            row = s.execute(select(PaperState.health, PaperState.health_updated_at)
                            .where(PaperState.account_id == self._id(s))).one_or_none()
        if row is None or row[0] is None:
            return None
        return {**row[0], "updated_at": row[1].isoformat(timespec="seconds")}


def _outcome(decision: dict, events: list[dict]) -> str:
    """What this account did with the decision: hold, approved, rejected, ignored:<reason>, ..."""
    sid = decision.get("signal_id")
    if sid is None:
        return decision.get("status") or "missing"
    if decision.get("direction") == "HOLD":
        return "hold"
    out = "evaluated"
    for e in events:
        if e.get("signal_id") != sid:
            continue
        if e["kind"] == SIGNAL:
            out = {"ignored": f"ignored:{e.get('reason')}", "close_opposite": "close_opposite"}.get(e.get("action"),
                                                                                                    out)
        elif e["kind"] == RISK_DECISION:
            out = "approved" if e.get("approved") else "rejected"
        elif e["kind"] == ORDER_REJECTED and e.get("code") == "execution_blocked":
            out = "execution_blocked"
    return out[:32]


def _snapshot(acc: int, equity: tuple, state: dict, meta: dict) -> dict:
    ts, eq, balance, exposure, drawdown, n_open = equity
    account = state["account"]
    realized = Decimal(str(account["realized_pnl"]))
    initial = Decimal(str(meta["backtest_config"]["initial_balance"]))
    eq = Decimal(str(eq))
    return {"account_id": acc, "timestamp": ms_to_dt(ts), "cash": Decimal(str(balance)), "equity": eq,
            "realized_pnl": realized, "unrealized_pnl": eq - initial - realized,       # Phase 9 identity
            "exposure": Decimal(str(exposure)), "drawdown": Decimal(str(drawdown)), "open_position_count": n_open,
            "open_positions": jsonable(account.get("positions", []))}


__all__ = ["PostgresPaperStore", "jsonable", "lock_key"]
