"""
app/services/monitoring.py
─────────────────────────────────────────────────────────────────────
Source health tracking, failure recording, and execution monitoring.

Public API
----------
    record_source_success(db, source)          → resets failure counters
    record_source_failure(db, source, reason)  → increments counters, logs
    auto_disable_if_needed(db, source)         → disables after N failures
    get_source_health_summary(db)              → list[dict] for admin API
    log_execution_time(func)                   → decorator (unchanged)
"""

import logging
import time
from datetime import datetime, timezone
from functools import wraps
from typing import Any, Callable

from sqlalchemy.orm import Session

from app.models import NewsSource, SourceStatus

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────
#  Constants
# ─────────────────────────────────────────────────────────────────────

#: Number of consecutive failures before a source is auto-disabled.
MAX_CONSECUTIVE_FAILURES: int = 5

#: Base backoff window in minutes for exponential retry schedule.
BACKOFF_BASE_MINUTES: int = 15

#: Cap the exponent so we don't wait more than ~32 hours between retries.
BACKOFF_MAX_EXPONENT: int = 6


# ─────────────────────────────────────────────────────────────────────
#  Source health recorders
# ─────────────────────────────────────────────────────────────────────


def record_source_success(db: Session, source: NewsSource) -> None:
    """
    Record a successful feed fetch.

    - Sets last_success_at to now (UTC).
    - Resets consecutive_failures to 0.
    - Clears last_failure_reason.
    - Does NOT commit — caller is responsible for the transaction.
    """
    now = datetime.now(timezone.utc)
    source.last_success_at = now
    source.consecutive_failures = 0
    source.last_failure_reason = None
    db.flush()
    logger.info(
        "[SOURCE OK] %s (%s) — consecutive_failures reset to 0",
        source.name,
        source.domain,
    )


def record_source_failure(
    db: Session,
    source: NewsSource,
    reason: str,
) -> None:
    """
    Record a feed fetch failure.

    - Sets last_failure_at to now (UTC).
    - Stores the reason string in last_failure_reason.
    - Increments consecutive_failures and retry_count.
    - Does NOT commit — caller is responsible for the transaction.
    """
    now = datetime.now(timezone.utc)
    source.last_failure_at = now
    source.last_failure_reason = reason[:1000]  # guard against huge stack traces
    source.consecutive_failures += 1
    source.retry_count += 1
    db.flush()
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
            "[SOURCE DEGRADED] %s (%s) reached %d consecutive RSS failures. "
            "Current health_status=%s reason=%r",
            source.name,
            source.domain,
            source.consecutive_failures,
            source.health_status,
            source.last_failure_reason,
        )


def auto_disable_if_needed(
    db: Session,
    source: NewsSource,
    max_failures: int = MAX_CONSECUTIVE_FAILURES,
) -> bool:
    """
    Disable a source when it has hit the consecutive-failure limit.

    Returns True if the source was just disabled, False otherwise.
    Does NOT commit — caller is responsible for the transaction.
    """
    if source.consecutive_failures >= max_failures and source.is_active:
        source.is_active = False
        db.flush()
        logger.error(
            "[SOURCE DISABLED] %s (%s) auto-disabled after %d consecutive failures. "
            "Last reason: %r. Re-enable via POST /api/v1/admin/sources/%d/enable",
            source.name,
            source.domain,
            source.consecutive_failures,
            source.last_failure_reason,
            source.id,
        )
        return True
    return False


# ─────────────────────────────────────────────────────────────────────
#  Source health summary (for admin endpoints)
# ─────────────────────────────────────────────────────────────────────


def get_source_health_summary(db: Session) -> list[dict]:
    """
    Return a list of health dicts for every NewsSource in the DB.

    Each dict has:
        id, name, domain, feed_url, is_active, health_status,
        last_fetched, last_success_at, last_failure_at,
        last_failure_reason, consecutive_failures, retry_count
    """
    sources = db.query(NewsSource).order_by(NewsSource.id).all()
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


def get_source_health_counts(db: Session) -> dict:
    """
    Return aggregate counts of source health states for the dashboard.

    Returns:
        {
            "total": int,
            "active": int,
            "degraded": int,
            "disabled": int,
            "sources": [ ... full health summary ... ]
        }
    """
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


# ─────────────────────────────────────────────────────────────────────
#  Execution timer decorator (unchanged from original)
# ─────────────────────────────────────────────────────────────────────


def log_execution_time(func: Callable) -> Callable:
    """Decorator to log the execution time of a function."""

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
