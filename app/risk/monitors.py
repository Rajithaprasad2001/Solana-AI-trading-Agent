"""Equity, drawdown, daily-loss and loss-streak monitoring.

The monitor is fed by whoever owns the account (the Phase 9 paper broker):
``observe_equity`` at every valuation and ``record_trade`` when a position
closes. Timestamps are UTC ms and must not go backwards.

    drawdown       (peak equity - equity) / peak equity          >= max_drawdown_pct   -> halt (manual resume)
    daily loss     (day start equity - equity) / day start equity >= max_daily_loss_pct -> halt until next UTC day
    loss streak    consecutive losing trades >= max_consecutive_losses -> no new trades for loss_streak_cooldown_ms
    cooldown       after any losing trade: no new trades for cooldown_after_loss_ms

Equity includes unrealized PnL, so an open losing position counts toward the
limits before it is closed. The day's starting equity is the first equity
observed in that UTC day. A winning trade resets the streak, and a break-even
trade leaves it unchanged. While the streak is at or above the limit, every
further loss starts a new streak cooldown.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from app.risk.config import RiskConfig
from app.risk.money import ZERO, D, RiskInputError, s

DAY_MS = 86_400_000


def utc_day(ts_ms: int) -> int:
    return int(ts_ms) // DAY_MS


def next_utc_midnight(ts_ms: int) -> int:
    return (utc_day(ts_ms) + 1) * DAY_MS


@dataclass
class RiskState:
    peak_equity: Decimal | None = None
    last_equity: Decimal | None = None
    day: int | None = None
    day_start_equity: Decimal | None = None
    max_drawdown_seen: Decimal = ZERO
    consecutive_losses: int = 0
    last_loss_ts: int | None = None
    cooldown_until_ms: int | None = None
    cooldown_reason: str | None = None
    last_event_ms: int | None = None
    trades: int = 0
    wins: int = 0
    losses: int = 0
    realized_pnl_today: Decimal = ZERO
    equity_history: list = field(default_factory=list)   # [(ts, equity)], bounded

    def to_dict(self) -> dict:
        return {"peak_equity": s(self.peak_equity), "last_equity": s(self.last_equity), "day": self.day,
                "day_start_equity": s(self.day_start_equity), "max_drawdown_seen": s(self.max_drawdown_seen),
                "consecutive_losses": self.consecutive_losses, "last_loss_ts": self.last_loss_ts,
                "cooldown_until_ms": self.cooldown_until_ms, "cooldown_reason": self.cooldown_reason,
                "last_event_ms": self.last_event_ms, "trades": self.trades, "wins": self.wins, "losses": self.losses,
                "realized_pnl_today": s(self.realized_pnl_today),
                "equity_history": [[t, s(e)] for t, e in self.equity_history]}

    @classmethod
    def from_dict(cls, d: dict) -> RiskState:
        """Inverse of ``to_dict`` (paper-trading persistence)."""
        dec = (lambda v: None if v is None else D(v))
        return cls(peak_equity=dec(d.get("peak_equity")), last_equity=dec(d.get("last_equity")), day=d.get("day"),
                   day_start_equity=dec(d.get("day_start_equity")),
                   max_drawdown_seen=D(d.get("max_drawdown_seen") or "0"),
                   consecutive_losses=int(d.get("consecutive_losses") or 0), last_loss_ts=d.get("last_loss_ts"),
                   cooldown_until_ms=d.get("cooldown_until_ms"), cooldown_reason=d.get("cooldown_reason"),
                   last_event_ms=d.get("last_event_ms"), trades=int(d.get("trades") or 0),
                   wins=int(d.get("wins") or 0), losses=int(d.get("losses") or 0),
                   realized_pnl_today=D(d.get("realized_pnl_today") or "0"),
                   equity_history=[(int(t), D(e)) for t, e in d.get("equity_history") or []])


class RiskMonitor:
    HISTORY = 500

    def __init__(self, config: RiskConfig, state: RiskState | None = None) -> None:
        self.config = config
        self.state = state or RiskState()

    def _clock(self, now_ms: int) -> int:
        now = int(now_ms)
        last = self.state.last_event_ms
        if last is not None and now < last:
            raise RiskInputError("portfolio_inconsistent", f"time went backwards: {now} < last event {last}")
        self.state.last_event_ms = now
        return now

    def observe_equity(self, equity, now_ms: int) -> None:
        st, now = self.state, self._clock(now_ms)
        eq = D(equity, "equity")
        if eq <= 0:
            raise RiskInputError("invalid_account_balance", f"equity must be > 0, got {eq}")
        if st.day != utc_day(now):
            st.day, st.day_start_equity, st.realized_pnl_today = utc_day(now), eq, ZERO
        st.peak_equity = eq if st.peak_equity is None else max(st.peak_equity, eq)
        st.last_equity = eq
        st.max_drawdown_seen = max(st.max_drawdown_seen, self.drawdown(eq))
        if not st.equity_history or st.equity_history[-1] != (now, eq):
            st.equity_history.append((now, eq))
            del st.equity_history[:-self.HISTORY]

    def record_trade(self, pnl, closed_at_ms: int) -> None:
        st, now = self.state, self._clock(closed_at_ms)
        pnl = D(pnl, "pnl")
        st.trades += 1
        if st.day == utc_day(now):
            st.realized_pnl_today += pnl
        if pnl > 0:
            st.wins += 1
            st.consecutive_losses = 0
        elif pnl < 0:
            st.losses += 1
            st.consecutive_losses += 1
            st.last_loss_ts = now
            c = self.config
            until, why = now + c.cooldown_after_loss_ms, "cooldown_after_loss"
            if st.consecutive_losses >= c.max_consecutive_losses:
                until, why = now + c.loss_streak_cooldown_ms, "consecutive_loss_limit"
            if st.cooldown_until_ms is None or until >= st.cooldown_until_ms:
                st.cooldown_until_ms, st.cooldown_reason = until, why

    # -------------------------------------------------------------- measures
    def drawdown(self, equity) -> Decimal:
        peak = self.state.peak_equity
        eq = D(equity, "equity")
        if peak is None or peak <= 0:
            return ZERO
        return max(ZERO, (peak - eq) / peak)

    def daily_loss(self, equity) -> Decimal:
        start = self.state.day_start_equity
        if start is None or start <= 0:
            return ZERO
        return max(ZERO, (start - D(equity, "equity")) / start)

    def daily_pnl(self, equity) -> Decimal:
        start = self.state.day_start_equity
        return ZERO if start is None else D(equity, "equity") - start

    def daily_floor(self) -> Decimal | None:
        """Equity at which the daily loss limit is hit."""
        start = self.state.day_start_equity
        return None if start is None else start * (1 - self.config.max_daily_loss_pct)

    def drawdown_floor(self) -> Decimal | None:
        peak = self.state.peak_equity
        return None if peak is None else peak * (1 - self.config.max_drawdown_pct)

    # ---------------------------------------------------------------- checks
    def breaches(self, equity, now_ms: int) -> list[dict]:
        """Active limit breaches: dicts with code, detail, halt ('manual' | 'next_day' | None), release_at."""
        c, st, out = self.config, self.state, []
        dd = self.drawdown(equity)
        if dd >= c.max_drawdown_pct:
            out.append({"code": "max_drawdown_reached", "halt": "manual", "release_at": None,
                        "detail": f"drawdown {dd:.4%} >= limit {c.max_drawdown_pct:.2%} (peak {st.peak_equity})"})
        dl = self.daily_loss(equity)
        if dl >= c.max_daily_loss_pct:
            out.append({"code": "daily_loss_limit_reached", "halt": "next_day", "release_at": next_utc_midnight(now_ms),
                        "detail": f"daily loss {dl:.4%} >= limit {c.max_daily_loss_pct:.2%} "
                                  f"(day start {st.day_start_equity})"})
        if st.cooldown_until_ms is not None and now_ms < st.cooldown_until_ms:
            out.append({"code": st.cooldown_reason, "halt": None, "release_at": st.cooldown_until_ms,
                        "detail": f"{st.consecutive_losses} consecutive loss(es); no new trades until "
                                  f"{st.cooldown_until_ms}"})
        return out
