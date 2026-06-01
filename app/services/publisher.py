"""
app/services/publisher.py
─────────────────────────────────────────────────────────────────────
Publisher service – handles admin review and publishing for NewsArticle.
Generates SEO slugs and meta tags upon approval.
"""

import logging
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.models import ArticleStatus, NewsArticle, ReviewQueue, ReviewStatus
from app.services.seo import build_seo_metadata

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ─────────────────────────────────────────────────────────────────────
#  Approve → Publish
# ─────────────────────────────────────────────────────────────────────


def approve_item(
    db: Session,
    queue_item: ReviewQueue,
    is_breaking: bool | None = None,
    notes: str | None = None,
) -> NewsArticle:
    if queue_item.status != ReviewStatus.PENDING:
        raise ValueError(f"Item {queue_item.id} is not pending.")

    article = queue_item.article

    # ── Update ReviewQueue ─────────────────────────────────────────
    queue_item.status = ReviewStatus.APPROVED
    queue_item.reviewed_at = _utcnow()
    queue_item.reviewer_notes = notes

    # ── Update Article to Published ────────────────────────────────
    article.status = ArticleStatus.PUBLISHED
    article.published_at = _utcnow()
    if is_breaking is not None:
        article.is_breaking = is_breaking
    elif article.is_breaking is None:
        article.is_breaking = False

    # ── SEO Generation ─────────────────────────────────────────────
    title = article.title_en or article.raw_title
    seo = build_seo_metadata(article.id, title, article.summary)
    article.slug = seo["slug"]
    article.meta_description = seo["meta_description"]
    article.og_title = seo["og_title"]
    article.og_description = seo["og_description"]
    article.canonical_url = seo["canonical_url"]

    db.commit()
    db.refresh(article)

    logger.info("Published article %d (slug: %s).", article.id, article.slug)
    return article


# ─────────────────────────────────────────────────────────────────────
#  Reject
# ─────────────────────────────────────────────────────────────────────


def reject_item(
    db: Session,
    queue_item: ReviewQueue,
    notes: str | None = None,
) -> NewsArticle:
    if queue_item.status != ReviewStatus.PENDING:
        raise ValueError(f"Item {queue_item.id} is not pending.")

    article = queue_item.article

    queue_item.status = ReviewStatus.REJECTED
    queue_item.reviewed_at = _utcnow()
    queue_item.reviewer_notes = notes

    article.status = ArticleStatus.REJECTED

    db.commit()
    db.refresh(article)

    logger.info("Rejected article %d.", article.id)
    return article


# ─────────────────────────────────────────────────────────────────────
#  Unpublish
# ─────────────────────────────────────────────────────────────────────


def unpublish(db: Session, article: NewsArticle) -> NewsArticle:
    article.status = ArticleStatus.DRAFT
    db.commit()
    db.refresh(article)
    logger.info("Unpublished article %d.", article.id)
    return article
