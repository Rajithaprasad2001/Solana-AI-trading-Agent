"""API settings from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

API_VERSION = "1.0.0"
API_PREFIX = "/api/v1"


def _origins() -> tuple[str, ...]:
    raw = os.environ.get("API_CORS_ORIGINS", "")
    out = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        if item == "*":
            raise RuntimeError("API_CORS_ORIGINS='*' is not allowed: list the dashboard origins explicitly")
        if not item.startswith(("http://", "https://")):
            raise RuntimeError(f"API_CORS_ORIGINS entry {item!r} must start with http:// or https://")
        out.append(item.rstrip("/"))
    return tuple(out)


@dataclass(frozen=True)
class ApiSettings:
    cors_origins: tuple[str, ...] = field(default_factory=_origins)
    default_page_size: int = 50
    max_page_size: int = 500
    max_offset: int = 1_000_000
    docs_enabled: bool = field(default_factory=lambda: os.environ.get("API_DOCS_ENABLED", "true").lower()
                               not in {"0", "false", "no"})


__all__ = ["API_PREFIX", "API_VERSION", "ApiSettings"]
