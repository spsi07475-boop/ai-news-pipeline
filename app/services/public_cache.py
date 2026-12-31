"""Memory + local-file cache for public news API responses.

Public app traffic should not spend Firestore reads just to check whether a
cached response exists. Render's filesystem is ephemeral, but a local JSON cache
still survives within the running container and avoids quota burn from repeated
feed refreshes, live-status polling, and browser previews.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from pathlib import Path
from time import time
from typing import Any

from app.config import settings
from fastapi.encoders import jsonable_encoder

logger = logging.getLogger(__name__)

# In-memory cache fallback: maps key -> (cached_at_epoch, value)
_MAX_CACHE_ENTRIES = 200
_cache: dict[str, tuple[float, Any]] = {}
_cache_lock = threading.Lock()
_disk_loaded = False
_persist_lock = threading.Lock()
_persist_scheduled = False


def _cache_path() -> Path:
    return Path(settings.public_news_cache_path)


def _load_disk_cache_once() -> None:
    global _disk_loaded
    if _disk_loaded:
        return
    with _cache_lock:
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


def _persist_disk_cache_now() -> None:
    global _persist_scheduled
    try:
        with _persist_lock:
            _persist_scheduled = False
            with _cache_lock:
                snapshot = dict(_cache)
            path = _cache_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                key: {"cached_at": cached_at, "value": value}
                for key, (cached_at, value) in snapshot.items()
            }
            fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
                    tmp_file.write(json.dumps(payload, separators=(",", ":")))
                os.replace(tmp_name, path)
            except Exception:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
    except Exception as exc:
        logger.debug("Failed to persist public cache file: %s", exc)


def _schedule_disk_persist() -> None:
    global _persist_scheduled
    with _persist_lock:
        if _persist_scheduled:
            return
        _persist_scheduled = True
    thread = threading.Thread(target=_persist_disk_cache_now, name="public-cache-persist", daemon=True)
    thread.start()


def get_public_cache(key: str, *, allow_stale: bool = False) -> Any | None:
    _load_disk_cache_once()

    with _cache_lock:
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
            return value

    return None


def set_public_cache(key: str, value: Any) -> Any:
    cached_at = time()
    encoded = jsonable_encoder(value)
    with _cache_lock:
        _cache.pop(key, None)
        if len(_cache) >= _MAX_CACHE_ENTRIES:
            stale_cutoff = cached_at - max(settings.public_news_stale_cache_seconds, 0)
            expired = [k for k, (ts, _) in _cache.items() if ts < stale_cutoff]
            for stale_key in expired:
                _cache.pop(stale_key, None)
            while len(_cache) >= _MAX_CACHE_ENTRIES:
                oldest = next(iter(_cache))
                _cache.pop(oldest, None)
        _cache[key] = (cached_at, encoded)
    _schedule_disk_persist()

    return value


def clear_public_news_cache() -> None:
    with _cache_lock:
        _cache.clear()
    try:
        _cache_path().unlink(missing_ok=True)
    except Exception as exc:
        logger.debug("Failed to clear public cache file: %s", exc)
