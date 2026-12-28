"""
Database maintenance tasks for production retention and health checks using Firestore.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from google.cloud import firestore
from app.models import ArticleStatus, PipelineRun
from app.services.firestore_utils import model_from_doc
from app.config import settings
from app.services.backup import _is_index_precondition_error, archive_articles_to_github
from app.services.public_cache import clear_public_news_cache

logger = logging.getLogger(__name__)

_health_cache_lock = threading.Lock()
_health_cache: dict[int, tuple[float, Any, dict[str, Any]]] = {}
_HEALTH_CACHE_MAX_ENTRIES = 16


def clear_database_health_cache() -> None:
    with _health_cache_lock:
        _health_cache.clear()


def _health_cache_ttl_seconds() -> int:
    raw = getattr(settings, "firestore_health_cache_seconds", 300)
    try:
        ttl = int(raw)
    except (TypeError, ValueError):
        ttl = 300
    return max(60, min(300, ttl))

PIPELINE_RUN_RETENTION_DAYS = 90
REVIEW_QUEUE_RETENTION_DAYS = 180
UNPUBLISHED_ARTICLE_RETENTION_DAYS = 180


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def live_news_cutoff(now: datetime | None = None) -> datetime:
    """UTC cutoff covering today, yesterday, and the day before yesterday."""
    tz = ZoneInfo(settings.news_timezone)
    local_now = (now or _utcnow()).astimezone(tz)
    local_cutoff = datetime.combine(
        local_now.date() - timedelta(days=max(1, settings.public_news_window_days) - 1),
        datetime.min.time(),
        tzinfo=tz,
    )
    return local_cutoff.astimezone(timezone.utc)


def article_news_datetime(data: dict[str, Any]) -> datetime | None:
    # The live window follows when the article was published into this app.
    # original_published_at remains the reader-facing source timestamp, but RSS
    # feeds sometimes expose an older/incorrect source date that must not hide a
    # newly approved story from the live feed.
    value = data.get("published_at") or data.get("created_at") or data.get("original_published_at")
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
        except ValueError:
            return None
    return None


ARCHIVE_BATCH_LIMIT = 500
CLEANUP_BATCH_LIMIT = 500


def archive_old_published_articles(
    db: firestore.Client,
    *,
    now: datetime | None = None,
    batch_limit: int = ARCHIVE_BATCH_LIMIT,
) -> dict[str, Any]:
    """Archive older published news to GitHub, then delete it from the live database."""
    cutoff = live_news_cutoff(now)
    old_docs: list[tuple[Any, dict[str, Any]]] = []
    base_query = db.collection("news_articles").where(
        filter=firestore.FieldFilter("status", "==", ArticleStatus.PUBLISHED.value)
    )
    try:
        ordered_query = base_query.order_by(
            "published_at", direction=firestore.Query.ASCENDING
        ).limit(batch_limit)
        docs = list(ordered_query.stream())
    except Exception as exc:
        if not _is_index_precondition_error(exc):
            raise
        logger.warning(
            "Ordered archive query failed (composite index may be missing); "
            "falling back to bounded unordered query: %s",
            exc,
        )
        docs = list(base_query.limit(batch_limit).stream())

    for doc in docs:
        data = doc.to_dict() or {}
        news_time = article_news_datetime(data)
        if news_time and news_time < cutoff:
            old_docs.append((doc, {"id": doc.id, **data}))

    result: dict[str, Any] = {
        "cutoff": cutoff.isoformat(),
        "found": len(old_docs),
        "archived": 0,
        "deleted": 0,
        "archive_url": None,
    }
    if not old_docs:
        return result

    archive_url = archive_articles_to_github([data for _, data in old_docs], cutoff=cutoff)
    if not archive_url:
        raise RuntimeError("GitHub archive did not return a file URL; no articles were deleted.")

    result["archive_url"] = archive_url
    result["archived"] = len(old_docs)
    for doc, _ in old_docs:
        doc.reference.delete()
        result["deleted"] += 1
    clear_public_news_cache()
    clear_database_health_cache()
    logger.info("Archived and removed older published news: %s", result)
    return result


def cleanup_old_records(
    db: firestore.Client,
    *,
    now: datetime | None = None,
    pipeline_run_days: int = PIPELINE_RUN_RETENTION_DAYS,
    review_queue_days: int = REVIEW_QUEUE_RETENTION_DAYS,
    unpublished_article_days: int = UNPUBLISHED_ARTICLE_RETENTION_DAYS,
) -> dict[str, int]:
    now = now or _utcnow()
    pipeline_cutoff = now - timedelta(days=pipeline_run_days)
    review_cutoff = now - timedelta(days=review_queue_days)
    article_cutoff = now - timedelta(days=unpublished_article_days)

    stats = {
        "pipeline_runs_deleted": 0,
        "review_queue_deleted": 0,
        "unpublished_articles_deleted": 0,
    }

    # Delete unpublished articles (bounded per run to protect free-tier read quota)
    articles = list(
        db.collection("news_articles")
        .where(filter=firestore.FieldFilter("created_at", "<", article_cutoff))
        .limit(CLEANUP_BATCH_LIMIT)
        .stream()
    )
    stale_article_ids = []
    for doc in articles:
        data = doc.to_dict() or {}
        if data.get("status") != ArticleStatus.PUBLISHED.value:
            stale_article_ids.append(doc.id)
            doc.reference.delete()
            stats["unpublished_articles_deleted"] += 1

    # Delete old review queue items using an indexed server-side cutoff filter
    old_reviews = list(
        db.collection("review_queue")
        .where(filter=firestore.FieldFilter("created_at", "<", review_cutoff))
        .limit(CLEANUP_BATCH_LIMIT)
        .stream()
    )
    deleted_review_ids: set[str] = set()
    for doc in old_reviews:
        doc.reference.delete()
        deleted_review_ids.add(doc.id)
        stats["review_queue_deleted"] += 1

    # Also remove review queue items linked to stale unpublished articles deleted above
    for i in range(0, len(stale_article_ids), 30):
        chunk = stale_article_ids[i : i + 30]
        orphan_reviews = list(
            db.collection("review_queue")
            .where(filter=firestore.FieldFilter("article_id", "in", chunk))
            .limit(CLEANUP_BATCH_LIMIT)
            .stream()
        )
        for doc in orphan_reviews:
            if doc.id in deleted_review_ids:
                continue
            doc.reference.delete()
            deleted_review_ids.add(doc.id)
            stats["review_queue_deleted"] += 1

    # Delete pipeline runs (bounded per run)
    runs = list(
        db.collection("pipeline_runs")
        .where(filter=firestore.FieldFilter("started_at", "<", pipeline_cutoff))
        .limit(CLEANUP_BATCH_LIMIT)
        .stream()
    )
    for doc in runs:
        doc.reference.delete()
        stats["pipeline_runs_deleted"] += 1

    logger.info("Database cleanup completed: %s", stats)
    clear_database_health_cache()
    return stats


def get_database_health(db: firestore.Client) -> dict[str, Any]:
    now = time.monotonic()
    ttl = _health_cache_ttl_seconds()
    cache_key = id(db)
    with _health_cache_lock:
        cached = _health_cache.get(cache_key)
        if cached is not None:
            cached_at, cached_db, cached_payload = cached
            if cached_db is db and (now - cached_at) < ttl:
                return dict(cached_payload)

    last_run = None
    try:
        docs = list(db.collection("pipeline_runs").order_by("started_at", direction=firestore.Query.DESCENDING).limit(1).stream())
        if docs:
            last_run = model_from_doc(PipelineRun, docs[0])
    except Exception:
        pass
        
    article_count = 0
    try:
        # Note: Firestore count() is billed, this is an aggregate query
        article_count = db.collection("news_articles").count().get()[0][0].value
    except Exception:
        pass
        
    queue_count = 0
    try:
        queue_count = db.collection("review_queue").count().get()[0][0].value
    except Exception:
        pass

    # Basic ping to check connection
    db_ok = False
    try:
        list(db.collection("health_check").limit(1).stream())
        db_ok = True
    except Exception:
        pass

    payload: dict[str, Any] = {
        "database_status": "ok" if db_ok else "degraded",
        "article_count": article_count,
        "queue_count": queue_count,
        "last_pipeline_run": {
            "id": last_run.id,
            "status": last_run.status,
            "started_at": last_run.started_at.isoformat() if last_run.started_at else None,
            "finished_at": last_run.finished_at.isoformat() if last_run.finished_at else None,
        } if last_run else None,
        "database_size_estimate_bytes": None, # Cannot easily estimate for firestore
    }

    with _health_cache_lock:
        # Prune expired entries and bound cache size
        expired_keys = [
            k for k, (ts, _, _) in _health_cache.items() if (now - ts) >= ttl
        ]
        for k in expired_keys:
            _health_cache.pop(k, None)
        if len(_health_cache) >= _HEALTH_CACHE_MAX_ENTRIES and cache_key not in _health_cache:
            oldest_key = min(_health_cache, key=lambda k: _health_cache[k][0])
            _health_cache.pop(oldest_key, None)
        _health_cache[cache_key] = (now, db, dict(payload))

    return payload
