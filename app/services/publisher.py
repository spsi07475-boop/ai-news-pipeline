"""
app/services/publisher.py
─────────────────────────────────────────────────────────────────────
Publisher service – handles admin review and publishing for NewsArticle.
Generates SEO slugs and meta tags upon approval.
"""

import logging
from datetime import datetime, timezone

from google.cloud import firestore
from app.models import ArticleStatus, NewsArticle, ReviewQueue, ReviewStatus
from app.services.seo import build_seo_metadata
from app.services.firestore_utils import model_from_doc
from app.services.wordpress import publish_article_to_wordpress

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def approve_item(
    db: firestore.Client,
    queue_item: ReviewQueue,
    is_breaking: bool | None = None,
    notes: str | None = None,
) -> NewsArticle:
    if queue_item.status != ReviewStatus.PENDING.value:
        raise ValueError(f"Item {queue_item.id} is not pending.")

    article_doc = db.collection("news_articles").document(queue_item.article_id).get()
    if not article_doc.exists:  # type: ignore[union-attr]
        raise ValueError(f"Article {queue_item.article_id} not found.")
    article = model_from_doc(NewsArticle, article_doc)

    # ── Update ReviewQueue ─────────────────────────────────────────
    queue_item.status = ReviewStatus.APPROVED.value
    queue_item.reviewed_at = _utcnow()
    queue_item.reviewer_notes = notes

    db.collection("review_queue").document(queue_item.id).update({
        "status": queue_item.status,
        "reviewed_at": queue_item.reviewed_at,
        "reviewer_notes": queue_item.reviewer_notes
    })

    # ── Update Article to Published ────────────────────────────────
    article.status = ArticleStatus.PUBLISHED.value
    article.published_at = _utcnow()
    if is_breaking is not None:
        article.is_breaking = is_breaking
    elif article.is_breaking is None:
        article.is_breaking = False

    title = article.title_en or article.raw_title
    seo = build_seo_metadata(article.id, title, article.summary)
    article.slug = seo["slug"]
    article.meta_description = seo["meta_description"]
    article.og_title = seo["og_title"]
    article.og_description = seo["og_description"]
    article.canonical_url = seo["canonical_url"]

    db.collection("news_articles").document(article.id).set(article.model_dump(exclude={"id"}))

    wp_url = publish_article_to_wordpress(article)
    if wp_url:
        logger.info("Published article %s to WordPress (slug: %s, url: %s).", article.id, article.slug, wp_url)
    else:
        logger.info("Published article %s locally (slug: %s). WordPress publish skipped or failed.", article.id, article.slug)

    return article


def reject_item(
    db: firestore.Client,
    queue_item: ReviewQueue,
    notes: str | None = None,
) -> NewsArticle:
    if queue_item.status != ReviewStatus.PENDING.value:
        raise ValueError(f"Item {queue_item.id} is not pending.")

    article_doc = db.collection("news_articles").document(queue_item.article_id).get()
    if not article_doc.exists:  # type: ignore[union-attr]
        raise ValueError(f"Article {queue_item.article_id} not found.")
    article = model_from_doc(NewsArticle, article_doc)

    queue_item.status = ReviewStatus.REJECTED.value
    queue_item.reviewed_at = _utcnow()
    queue_item.reviewer_notes = notes

    db.collection("review_queue").document(queue_item.id).update({
        "status": queue_item.status,
        "reviewed_at": queue_item.reviewed_at,
        "reviewer_notes": queue_item.reviewer_notes
    })

    article.status = ArticleStatus.REJECTED.value
    db.collection("news_articles").document(article.id).update({"status": article.status})

    logger.info("Rejected article %s.", article.id)
    return article


def unpublish(db: firestore.Client, article: NewsArticle) -> NewsArticle:
    article.status = ArticleStatus.DRAFT.value
    db.collection("news_articles").document(article.id).update({"status": article.status})
    logger.info("Unpublished article %s.", article.id)
    return article
