"""Memory + local-file cache for public news API responses.

Public app traffic should not spend Firestore reads just to check whether a
cached response exists. Render's filesystem is ephemeral, but a local JSON cache
still survives within the running container and avoids quota burn from repeated
feed refreshes, live-status polling, and browser previews.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from copy import deepcopy
from time import time
from typing import Any

from app.config import settings
from fastapi.encoders import jsonable_encoder

logger = logging.getLogger(__name__)

# In-memory cache fallback: maps key -> (cached_at_epoch, value)
_cache: dict[str, tuple[float, Any]] = {}
_disk_loaded = False


def _cache_path() -> Path:
    return Path(settings.public_news_cache_path)


def _load_disk_cache_once() -> None:
    global _disk_loaded
    if _disk_loaded:
        return
    _disk_loaded = True

    try:
        path = _cache_path()
        if not path.exists():
            return
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return
        for key, entry in data.items():
            if not isinstance(entry, dict):
                continue
            cached_at = float(entry.get("cached_at", 0.0))
            _cache[str(key)] = (cached_at, entry.get("value"))
    except Exception as exc:
        logger.debug("Failed to load public cache file: %s", exc)


def _persist_disk_cache() -> None:
    try:
        path = _cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            key: {"cached_at": cached_at, "value": jsonable_encoder(value)}
            for key, (cached_at, value) in _cache.items()
        }
        path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    except Exception as exc:
        logger.debug("Failed to persist public cache file: %s", exc)


def get_public_cache(key: str, *, allow_stale: bool = False) -> Any | None:
    _load_disk_cache_once()

    entry = _cache.get(key)
    max_age = (
        settings.public_news_stale_cache_seconds
        if allow_stale
        else settings.public_news_cache_ttl_seconds
    )

    if entry:
        cached_at, value = entry
        age = time() - cached_at
        if age <= max(max_age, 0):
            return deepcopy(value)

    return None


def set_public_cache(key: str, value: Any) -> Any:
    cached_at = time()
    _cache[key] = (cached_at, jsonable_encoder(deepcopy(value)))
    _persist_disk_cache()

    return value


def clear_public_news_cache() -> None:
    _cache.clear()
    try:
        _cache_path().unlink(missing_ok=True)
    except Exception as exc:
        logger.debug("Failed to clear public cache file: %s", exc)
