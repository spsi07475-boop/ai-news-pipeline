"""
Database maintenance tasks for production retention and health checks.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, or_, text
from sqlalchemy.orm import Session

from app.database import engine, ping_db
from app.models import ArticleStatus, NewsArticle, PipelineRun, ReviewQueue

logger = logging.getLogger(__name__)

PIPELINE_RUN_RETENTION_DAYS = 90
REVIEW_QUEUE_RETENTION_DAYS = 180
UNPUBLISHED_ARTICLE_RETENTION_DAYS = 180


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def cleanup_old_records(
    db: Session,
    *,
    now: datetime | None = None,
    pipeline_run_days: int = PIPELINE_RUN_RETENTION_DAYS,
    review_queue_days: int = REVIEW_QUEUE_RETENTION_DAYS,
    unpublished_article_days: int = UNPUBLISHED_ARTICLE_RETENTION_DAYS,
) -> dict[str, int]:
    """Delete stale operational records and return deletion counts."""
    now = now or _utcnow()
    pipeline_cutoff = now - timedelta(days=pipeline_run_days)
    review_cutoff = now - timedelta(days=review_queue_days)
    article_cutoff = now - timedelta(days=unpublished_article_days)

    stale_article_ids = [
        row[0]
        for row in db.query(NewsArticle.id)
        .filter(
            NewsArticle.status != ArticleStatus.PUBLISHED,
            NewsArticle.created_at < article_cutoff,
        )
        .all()
    ]

    review_filters = [ReviewQueue.created_at < review_cutoff]
    if stale_article_ids:
        review_filters.append(ReviewQueue.article_id.in_(stale_article_ids))

    old_review_queue = db.query(ReviewQueue).filter(or_(*review_filters))
    review_queue_deleted = old_review_queue.delete(synchronize_session=False)

    old_unpublished_articles = db.query(NewsArticle).filter(
        NewsArticle.status != ArticleStatus.PUBLISHED,
        NewsArticle.created_at < article_cutoff,
    )
    unpublished_articles_deleted = old_unpublished_articles.delete(
        synchronize_session=False
    )

    old_pipeline_runs = db.query(PipelineRun).filter(
        PipelineRun.started_at < pipeline_cutoff
    )
    pipeline_runs_deleted = old_pipeline_runs.delete(synchronize_session=False)

    stats = {
        "pipeline_runs_deleted": pipeline_runs_deleted,
        "review_queue_deleted": review_queue_deleted,
        "unpublished_articles_deleted": unpublished_articles_deleted,
    }
    db.commit()

    logger.info("Database cleanup completed: %s", stats)
    return stats


def estimate_database_size_bytes(db: Session) -> int | None:
    """Return an approximate database size for PostgreSQL or SQLite."""
    dialect = db.bind.dialect.name if db.bind is not None else engine.dialect.name
    try:
        if dialect == "postgresql":
            return int(db.execute(text("SELECT pg_database_size(current_database())")).scalar() or 0)
        if dialect == "sqlite":
            page_count = int(db.execute(text("PRAGMA page_count")).scalar() or 0)
            page_size = int(db.execute(text("PRAGMA page_size")).scalar() or 0)
            return page_count * page_size
    except Exception as exc:
        logger.warning("Could not estimate database size: %s", exc)
    return None


def get_database_health(db: Session) -> dict[str, Any]:
    """Return database health details for the admin endpoint."""
    last_run = db.query(PipelineRun).order_by(PipelineRun.id.desc()).first()
    article_count = db.query(func.count(NewsArticle.id)).scalar() or 0
    queue_count = db.query(func.count(ReviewQueue.id)).scalar() or 0

    return {
        "database_status": "ok" if ping_db() else "degraded",
        "article_count": article_count,
        "queue_count": queue_count,
        "last_pipeline_run": {
            "id": last_run.id,
            "status": last_run.status,
            "started_at": last_run.started_at,
            "finished_at": last_run.finished_at,
        }
        if last_run
        else None,
        "database_size_estimate_bytes": estimate_database_size_bytes(db),
    }
