"""
Database maintenance tasks for production retention and health checks using Firestore.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from google.cloud import firestore
from app.models import ArticleStatus, PipelineRun
from app.services.firestore_utils import model_from_doc

logger = logging.getLogger(__name__)

PIPELINE_RUN_RETENTION_DAYS = 90
REVIEW_QUEUE_RETENTION_DAYS = 180
UNPUBLISHED_ARTICLE_RETENTION_DAYS = 180


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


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

    # Delete unpublished articles
    articles = list(db.collection("news_articles").where(filter=firestore.FieldFilter("created_at", "<", article_cutoff)).stream())
    stale_article_ids = []
    for doc in articles:
        data = doc.to_dict() or {}
        if data.get("status") != ArticleStatus.PUBLISHED.value:
            stale_article_ids.append(doc.id)
            doc.reference.delete()
            stats["unpublished_articles_deleted"] += 1

    # Delete review queue items
    reviews = list(db.collection("review_queue").stream())
    for doc in reviews:
        data = doc.to_dict() or {}
        created_at = data.get("created_at")
        article_id = data.get("article_id")
        
        # We handle datetime parsing properly in real prod, assume they are datetime objects if using pydantic
        if isinstance(created_at, datetime) and created_at < review_cutoff:
            doc.reference.delete()
            stats["review_queue_deleted"] += 1
        elif article_id in stale_article_ids:
            doc.reference.delete()
            stats["review_queue_deleted"] += 1

    # Delete pipeline runs
    runs = list(db.collection("pipeline_runs").where(filter=firestore.FieldFilter("started_at", "<", pipeline_cutoff)).stream())
    for doc in runs:
        doc.reference.delete()
        stats["pipeline_runs_deleted"] += 1

    logger.info("Database cleanup completed: %s", stats)
    return stats


def get_database_health(db: firestore.Client) -> dict[str, Any]:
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

    return {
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
