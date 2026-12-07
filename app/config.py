"""Environment-based settings. Real-money trading is off and cannot be enabled here."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    data_cache_dir: Path = field(
        default_factory=lambda: Path(os.environ.get("DATA_CACHE_DIR", "data/cache"))
    )
    exchange_id: str = field(
        default_factory=lambda: os.environ.get("EXCHANGE_ID", "binance")
    )
    symbol: str = field(default_factory=lambda: os.environ.get("SYMBOL", "SOL/USDT"))
    primary_timeframe: str = field(
        default_factory=lambda: os.environ.get("PRIMARY_TIMEFRAME", "1h")
    )
    backfill_days: int = field(
        default_factory=lambda: int(os.environ.get("BACKFILL_DAYS", "730"))
    )
    live_trading_enabled: bool = field(
        default_factory=lambda: _env_bool("LIVE_TRADING_ENABLED", False)
    )

    def __post_init__(self) -> None:
        if self.live_trading_enabled:
            raise RuntimeError(
                "LIVE_TRADING_ENABLED=true is not supported: this platform is "
                "research and paper trading only."
            )


def get_settings() -> Settings:
    return Settings()
