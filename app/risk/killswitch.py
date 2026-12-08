"""Global trading safety switch (paper trading only).

    DISABLED  default. Nothing is approved. Must be enabled explicitly, by a named operator.
    ENABLED   paper trading may be approved (every other risk check still applies).
    HALTED    stopped by a breach or a manual kill. Nothing is approved.

A HALTED switch returns to ENABLED only by ``resume`` (operator + reason).
The one exception is a halt whose every active reason is the daily loss limit:
it is released automatically at the next UTC midnight.

The switch has no live mode. ``enable(mode="live")`` raises: real-money
trading is not supported (see ``app.config.Settings``). Every change is
recorded with time, operator and reason. ``save``/``load`` persist the state
as JSON with an atomic write.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

ENABLED, DISABLED, HALTED = "ENABLED", "DISABLED", "HALTED"
STATES = (ENABLED, DISABLED, HALTED)
AUTO_RELEASE = frozenset({"daily_loss_limit_reached"})


class LiveTradingForbidden(RuntimeError):
    pass


class KillSwitchError(RuntimeError):
    pass


class KillSwitch:
    MAX_EVENTS = 1000

    def __init__(self, state: str = DISABLED) -> None:
        if state not in STATES:
            raise KillSwitchError(f"unknown state {state!r}")
        self.state = state
        self.mode = "paper"
        self.halts: dict[str, dict] = {}       # code -> {detail, at, release_at}
        self.events: list[dict] = []

    # ------------------------------------------------------------- queries
    def allows_trading(self, now_ms: int) -> bool:
        self._auto_release(now_ms)
        return self.state == ENABLED

    def blocking_reason(self, now_ms: int) -> tuple[str, str] | None:
        if self.allows_trading(now_ms):
            return None
        if self.state == DISABLED:
            return "kill_switch_disabled", "trading is disabled (default); an operator must enable paper trading"
        codes = ", ".join(sorted(self.halts)) or "manual"
        return "kill_switch_halted", f"trading halted: {codes}"

    # ------------------------------------------------------------- changes
    def _log(self, now_ms: int, event: str, **kw) -> None:
        self.events.append({"at": int(now_ms), "event": event, "state": self.state, **kw})
        del self.events[:-self.MAX_EVENTS]

    def enable(self, *, by: str, reason: str, now_ms: int, mode: str = "paper") -> None:
        if mode != "paper":
            raise LiveTradingForbidden("real-money trading is not supported: the kill switch has no live mode")
        if not by or not reason:
            raise KillSwitchError("enabling needs an operator name and a reason")
        if self.state == HALTED:
            raise KillSwitchError(f"switch is HALTED ({sorted(self.halts)}): use resume() after review")
        self.state = ENABLED
        self._log(now_ms, "enable", by=by, reason=reason, mode=mode)

    def disable(self, *, by: str, reason: str, now_ms: int) -> None:
        """Turn paper trading off. A HALTED switch stays HALTED (its reasons must be reviewed via resume)."""
        if self.state == HALTED:
            self._log(now_ms, "disable_requested_while_halted", by=by, reason=reason)
            return
        self.state = DISABLED
        self._log(now_ms, "disable", by=by, reason=reason)

    def kill(self, *, by: str, reason: str, now_ms: int) -> None:
        """Manual emergency stop."""
        self.halt("manual_kill_switch", f"{by}: {reason}", now_ms)

    def halt(self, code: str, detail: str, now_ms: int, release_at: int | None = None) -> None:
        new = code not in self.halts
        if code in AUTO_RELEASE and release_at is not None:
            prev = self.halts.get(code, {}).get("release_at")
            release_at = max(release_at, prev) if prev else release_at
        else:
            release_at = None
        self.halts[code] = {"detail": detail, "at": int(now_ms), "release_at": release_at}
        if self.state != HALTED or new:
            self.state = HALTED
            self._log(now_ms, "halt", code=code, detail=detail, release_at=release_at)

    def resume(self, *, by: str, reason: str, now_ms: int) -> None:
        if self.state != HALTED:
            raise KillSwitchError(f"resume() applies to HALTED, state is {self.state}")
        if not by or not reason:
            raise KillSwitchError("resuming needs an operator name and a reason")
        cleared = sorted(self.halts)
        self.halts.clear()
        self.state = ENABLED
        self._log(now_ms, "resume", by=by, reason=reason, cleared=cleared)

    def _auto_release(self, now_ms: int) -> None:
        if self.state != HALTED or not self.halts:
            return
        if all(c in AUTO_RELEASE and h["release_at"] is not None and now_ms >= h["release_at"]
               for c, h in self.halts.items()):
            cleared = sorted(self.halts)
            self.halts.clear()
            self.state = ENABLED
            self._log(now_ms, "auto_release", cleared=cleared)

    # --------------------------------------------------------- persistence
    def to_dict(self) -> dict:
        return {"state": self.state, "mode": self.mode, "halts": self.halts, "events": self.events}

    @classmethod
    def from_dict(cls, d: dict) -> KillSwitch:
        if d.get("mode", "paper") != "paper":
            raise LiveTradingForbidden("stored kill switch is not in paper mode")
        ks = cls(d.get("state", DISABLED))
        ks.halts = {k: dict(v) for k, v in d.get("halts", {}).items()}
        ks.events = list(d.get("events", []))
        if ks.state == HALTED and not ks.halts:
            ks.halts["manual_kill_switch"] = {"detail": "restored HALTED without reasons", "at": None,
                                              "release_at": None}
        return ks

    def save(self, path: str | Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".killswitch.")
        try:
            with os.fdopen(fd, "w") as fh:
                json.dump(self.to_dict(), fh, indent=1)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    @classmethod
    def load(cls, path: str | Path) -> KillSwitch:
        """Missing file -> DISABLED (the safe default)."""
        path = Path(path)
        if not path.exists():
            return cls()
        return cls.from_dict(json.loads(path.read_text()))
