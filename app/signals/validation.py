"""SignalValidator: structural checks of a signal before it may be handed to risk validation (V1-V8).

This is NOT the risk manager. It only checks that a signal is internally
consistent and still current. Position sizing, exposure and loss limits belong
to the independent risk validator (Phase 8, ``app.signals.interfaces``).

V1 actionable     direction is BUY or SELL (HOLD is never executable)
V2 integrity      the content hash matches the stored one (nothing edited after generation)
V3 levels         SELL: take_profit < entry < stop_loss; BUY: stop_loss < entry < take_profit; all > 0
V4 risk/reward    gross R:R recomputed from the levels matches the stored value; net R:R >= min_rr
V5 provenance     engine version, config id, feature schema id present; ML model id when ML was used
V6 expiry         now <= valid_until_ts and now >= signal_ts (no signal from the future)
V7 entry drift    |current price - entry reference| <= max_entry_drift_atr x ATR at signal time
V8 duplicate      the setup key was not already accepted (caller supplies the accepted keys)
"""

from __future__ import annotations

from dataclasses import dataclass

from app.signals.config import SignalConfig
from app.signals.types import BUY, SELL, Signal


@dataclass(frozen=True)
class ValidationResult:
    signal_id: str
    valid: bool
    failures: tuple            # ((code, detail), ...)
    checked_at_ms: int

    def to_dict(self) -> dict:
        return {"signal_id": self.signal_id, "valid": self.valid, "checked_at_ms": self.checked_at_ms,
                "failures": [{"code": c, "detail": d} for c, d in self.failures]}


class SignalValidator:
    def __init__(self, config: SignalConfig | None = None) -> None:
        self.config = config or SignalConfig()

    def check(self, signal: Signal, *, now_ms: int, current_price: float | None = None,
              expected_hash: str | None = None, accepted_setups=()) -> ValidationResult:
        c, f = self.config, []
        if signal.direction not in (BUY, SELL):
            f.append(("not_actionable", f"{signal.direction} signals are never executable"))
            return ValidationResult(signal.signal_id, False, tuple(f), int(now_ms))
        if signal.executable:
            f.append(("executable_flag", "a signal must never be marked executable"))
        if expected_hash is not None and signal.content_hash != expected_hash:
            f.append(("tampered", "content hash differs from the hash recorded at generation"))

        e, sl, tp = signal.entry_reference, signal.stop_loss, signal.take_profit
        if None in (e, sl, tp) or min(e, sl, tp) <= 0:
            f.append(("invalid_levels", f"entry {e}, stop {sl}, target {tp} must all be positive"))
        else:
            ordered = sl < e < tp if signal.direction == BUY else tp < e < sl
            if not ordered:
                f.append(("invalid_stop_loss" if (sl >= e if signal.direction == BUY else sl <= e) else "invalid_take_profit",
                          f"{signal.direction}: need {'stop < entry < target' if signal.direction == BUY else 'target < entry < stop'}"
                          f" (stop {sl}, entry {e}, target {tp})"))
            else:
                rr = abs(tp - e) / abs(e - sl)
                if signal.risk_reward is None or abs(rr - signal.risk_reward) > 1e-3:
                    f.append(("invalid_risk_reward", f"stored R:R {signal.risk_reward} != recomputed {rr:.4f}"))
        if signal.risk_reward_net is None or signal.risk_reward_net < c.min_rr:
            f.append(("invalid_risk_reward", f"net R:R {signal.risk_reward_net} below the minimum {c.min_rr:g}"))

        if not (signal.engine_version and signal.config_id and signal.feature_schema_id):
            f.append(("missing_provenance", "engine version, config id and feature schema id are required"))
        if signal.model and signal.model.get("used_in_decision") and not signal.model.get("model_id"):
            f.append(("missing_provenance", "ML was used but no model id is recorded"))

        if now_ms < signal.signal_ts:
            f.append(("future_signal", f"signal time {signal.signal_ts} is after now {now_ms}"))
        if signal.valid_until_ts is None or now_ms > signal.valid_until_ts:
            f.append(("expired", f"valid until {signal.valid_until_ts}, now {now_ms}"))

        if current_price is not None:
            atr = (signal.smc_context or {}).get("atr")
            if not atr or atr <= 0:
                f.append(("missing_atr", "cannot check entry drift without the ATR at signal time"))
            elif abs(current_price - e) > c.max_entry_drift_atr * atr:
                f.append(("entry_drift", f"price {current_price} is {abs(current_price - e) / atr:.2f} ATR from the "
                                         f"entry reference {e} (max {c.max_entry_drift_atr:g})"))
            elif (signal.direction == BUY and current_price <= sl) or (signal.direction == SELL and current_price >= sl):
                f.append(("invalidated", f"price {current_price} is already beyond the stop {sl}"))

        key = (signal.setup or {}).get("key")
        if key and key in set(accepted_setups):
            f.append(("duplicate_signal", f"setup {key} was already accepted"))
        return ValidationResult(signal.signal_id, not f, tuple(f), int(now_ms))
