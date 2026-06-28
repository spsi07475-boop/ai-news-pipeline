"""
Hybrid persistent cache for public news API responses using Firestore and in-memory fallback.

This reduces Firestore reads for repeated user traffic on Render, surviving container restarts.
"""

from __future__ import annotations

import hashlib
import logging
from copy import deepcopy
from time import time
from typing import Any

from app.config import settings

logger = logging.getLogger(__name__)

# In-memory cache fallback: maps key -> (cached_at_epoch, value)
_cache: dict[str, tuple[float, Any]] = {}


def _safe_doc_id(key: str) -> str:
    """Hash the cache key to get an alphanumeric Firestore document ID."""
    return hashlib.md5(key.encode("utf-8")).hexdigest()


def get_public_cache(key: str, *, allow_stale: bool = False) -> Any | None:
    # 1. Check in-memory cache first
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
        if not allow_stale:
            _cache.pop(key, None)

    # 2. Check Firestore cache
    try:
        from app.database import get_firestore_client
        db = get_firestore_client()
        # Look up cached document using the safe document ID
        doc_ref = db.collection("public_cache").document(_safe_doc_id(key))
        doc = doc_ref.get()
        if doc.exists:
            data = doc.to_dict()
            if data:
                cached_at = data.get("cached_at", 0.0)
                value = data.get("value")
                age = time() - cached_at
                if age <= max(max_age, 0):
                    # Save back to memory cache for fast subsequent lookups
                    _cache[key] = (cached_at, value)
                    return deepcopy(value)
                
                # Cache expired, clean up Firestore document
                if not allow_stale:
                    try:
                        doc_ref.delete()
                    except Exception:
                        pass
    except Exception as e:
        logger.debug("Failed to retrieve public cache from Firestore: %s", e)

    return None


def set_public_cache(key: str, value: Any) -> Any:
    cached_at = time()
    # 1. Save in-memory
    _cache[key] = (cached_at, deepcopy(value))

    # 2. Save in Firestore
    try:
        from app.database import get_firestore_client
        db = get_firestore_client()
        doc_ref = db.collection("public_cache").document(_safe_doc_id(key))
        doc_ref.set({
            "cached_at": cached_at,
            "value": value
        })
    except Exception as e:
        logger.debug("Failed to persist public cache to Firestore: %s", e)

    return value


def clear_public_news_cache() -> None:
    # 1. Clear in-memory cache
    _cache.clear()

    # 2. Delete cache documents in Firestore
    try:
        from app.database import get_firestore_client
        db = get_firestore_client()
        docs = db.collection("public_cache").stream()
        for doc in docs:
            try:
                doc.reference.delete()
            except Exception:
                pass
    except Exception as e:
        logger.debug("Failed to clear Firestore public cache collection: %s", e)
