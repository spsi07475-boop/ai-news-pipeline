"""
Small in-memory cache for public news API responses.

This reduces Firestore reads for repeated user traffic on Render. It is per
process, which is enough for the current single-worker deployment.
"""

from __future__ import annotations

from copy import deepcopy
from time import monotonic
from typing import Any

from app.config import settings

_cache: dict[str, tuple[float, Any]] = {}


def get_public_cache(key: str, *, allow_stale: bool = False) -> Any | None:
    entry = _cache.get(key)
    if not entry:
        return None

    cached_at, value = entry
    age = monotonic() - cached_at
    max_age = (
        settings.public_news_stale_cache_seconds
        if allow_stale
        else settings.public_news_cache_ttl_seconds
    )
    if age <= max(max_age, 0):
        return deepcopy(value)

    if not allow_stale:
        return None

    _cache.pop(key, None)
    return None


def set_public_cache(key: str, value: Any) -> Any:
    _cache[key] = (monotonic(), deepcopy(value))
    return value


def clear_public_news_cache() -> None:
    _cache.clear()
