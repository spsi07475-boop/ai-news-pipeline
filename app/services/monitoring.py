"""
app/services/monitoring.py
─────────────────────────────────────────────────────────────────────
Source health tracking, failure recording, and execution monitoring using Firestore.
"""

import logging
import time
from datetime import datetime, timezone
from functools import wraps
from typing import Any, Callable

from google.cloud import firestore
from app.models import NewsSource, SourceStatus
from app.services.firestore_utils import model_from_doc

logger = logging.getLogger(__name__)

MAX_CONSECUTIVE_FAILURES: int = 5
BACKOFF_BASE_MINUTES: int = 15
BACKOFF_MAX_EXPONENT: int = 6


def record_source_success(db: firestore.Client, source: NewsSource) -> None:
    now = datetime.now(timezone.utc)
    source.last_success_at = now
    source.consecutive_failures = 0
    source.last_failure_reason = None
    
    if source.id:
        db.collection("news_sources").document(source.id).update({
            "last_success_at": now,
            "consecutive_failures": 0,
            "last_failure_reason": None
        })
    logger.info(
        "[SOURCE OK] %s (%s) — consecutive_failures reset to 0",
        source.name,
        source.domain,
    )


def record_source_failure(
    db: firestore.Client,
    source: NewsSource,
    reason: str,
) -> None:
    now = datetime.now(timezone.utc)
    reason_str = reason[:1000]
    source.last_failure_at = now
    source.last_failure_reason = reason_str
    source.consecutive_failures += 1
    source.retry_count += 1
    
    if source.id:
        db.collection("news_sources").document(source.id).update({
            "last_failure_at": now,
            "last_failure_reason": reason_str,
            "consecutive_failures": firestore.Increment(1),
            "retry_count": firestore.Increment(1)
        })
        
    logger.warning(
        "[SOURCE FAIL] %s (%s) — consecutive_failures=%d retry_count=%d reason=%r",
        source.name,
        source.domain,
        source.consecutive_failures,
        source.retry_count,
        reason,
    )
    if source.consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
        logger.warning(
            "[SOURCE DEGRADED] %s (%s) reached %d consecutive RSS failures.",
            source.name,
            source.domain,
            source.consecutive_failures
        )


def auto_disable_if_needed(
    db: firestore.Client,
    source: NewsSource,
    max_failures: int = MAX_CONSECUTIVE_FAILURES,
) -> bool:
    if source.consecutive_failures >= max_failures and source.is_active:
        source.is_active = False
        if source.id:
            db.collection("news_sources").document(source.id).update({
                "is_active": False
            })
        logger.error(
            "[SOURCE DISABLED] %s (%s) auto-disabled after %d consecutive failures.",
            source.name,
            source.domain,
            source.consecutive_failures
        )
        return True
    return False


def get_source_health_summary(db: firestore.Client) -> list[dict]:
    docs = db.collection("news_sources").stream()
    sources = []
    for doc in docs:
        src = model_from_doc(NewsSource, doc)
        sources.append(src)
        
    return [
        {
            "id": src.id,
            "name": src.name,
            "domain": src.domain,
            "feed_url": src.feed_url,
            "is_active": src.is_active,
            "health_status": src.health_status,
            "last_fetched": src.last_fetched,
            "last_success_at": src.last_success_at,
            "last_failure_at": src.last_failure_at,
            "last_failure_reason": src.last_failure_reason,
            "consecutive_failures": src.consecutive_failures,
            "retry_count": src.retry_count,
        }
        for src in sources
    ]


def get_source_health_counts(db: firestore.Client) -> dict:
    summary = get_source_health_summary(db)
    active = sum(1 for s in summary if s["health_status"] == SourceStatus.ACTIVE.value)
    degraded = sum(1 for s in summary if s["health_status"] == SourceStatus.DEGRADED.value)
    disabled = sum(1 for s in summary if s["health_status"] == SourceStatus.DISABLED.value)
    return {
        "total": len(summary),
        "active": active,
        "degraded": degraded,
        "disabled": disabled,
        "sources": summary,
    }


def log_execution_time(func: Callable) -> Callable:
    @wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        start_time = time.perf_counter()
        try:
            return func(*args, **kwargs)
        finally:
            end_time = time.perf_counter()
            duration_ms = (end_time - start_time) * 1000
            logger.info("%s executed in %.2f ms", func.__name__, duration_ms)

    return wrapper
