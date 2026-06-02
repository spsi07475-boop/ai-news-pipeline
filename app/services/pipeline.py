"""
app/services/pipeline.py
─────────────────────────────────────────────────────────────────────
End-to-end pipeline orchestrator using the new NewsArticle architecture.
"""

import logging
from datetime import datetime, timezone
from threading import Lock

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    ArticleStatus,
    NewsArticle,
    PipelineRun,
    ReviewQueue,
    ReviewStatus,
    RunStatus,
)
from app.services.categorizer import categorize_article
from app.services.cleaner import clean_article
from app.services.collector import collect_all_articles
from app.services.dedup import (
    article_already_seen,
    article_dedup_key,
    content_already_seen,
    content_fingerprint,
)
from app.services.summarizer import process_ai_enrichment
from app.services.seo import build_seo_metadata, detect_breaking
from app.services.translator import translate_article, TranslationError

logger = logging.getLogger(__name__)
_run_lock = Lock()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _fail_article(db: Session, article: NewsArticle, error: str) -> None:
    article.status = ArticleStatus.FAILED
    article.error_message = error
    article.updated_at = _utcnow()
    db.flush()


def _process_article(db: Session, raw_dict: dict, stats: dict) -> None:
    """
    Run one raw article dict through the processing pipeline.
    Mutates stats in-place.
    """
    url = raw_dict.get("original_url", "")
    dedup_key = article_dedup_key(raw_dict)

    # ── Dedup (URL) ────────────────────────────────────────────────
    if article_already_seen(db, raw_dict):
        stats["skipped_dedup"] = stats.get("skipped_dedup", 0) + 1
        logger.debug("Skipped duplicate article: url=%s dedup_key=%s", url, dedup_key)
        return

    # ── Create Draft NewsArticle ───────────────────────────────────
    article = NewsArticle(
        source_id=raw_dict["source_id"],
        url_hash=dedup_key,
        dedup_key=dedup_key,
        original_url=url,
        original_language=raw_dict.get("raw_language", "en"),
        raw_title=raw_dict.get("raw_title", "Untitled"),
        raw_content=raw_dict.get("raw_content"),
        image_url=raw_dict.get("image_url"),
        author=raw_dict.get("author"),
        original_published_at=raw_dict.get("published_at"),
        status=ArticleStatus.DRAFT,
    )
    db.add(article)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        stats["skipped_dedup"] = stats.get("skipped_dedup", 0) + 1
        logger.info("Skipped duplicate article after unique constraint hit: %s", url)
        return
    stats["new_raw"] = stats.get("new_raw", 0) + 1

    try:
        # ── Clean ──────────────────────────────────────────────────
        data = clean_article(raw_dict)
        clean_content = data.get("clean_content")
        clean_title = data.get("clean_title")

        # ── Dedup (Content) ────────────────────────────────────────
        fp = content_fingerprint(clean_content or clean_title or "")
        article.content_fingerprint = fp
        if content_already_seen(db, fp, exclude_article_id=article.id):
            stats["skipped_dedup"] = stats.get("skipped_dedup", 0) + 1
            article.status = ArticleStatus.REJECTED
            article.error_message = "Rejected: Duplicate content"
            logger.debug("Near-duplicate content flagged: %s", url)
            return

        # ── Translate ──────────────────────────────────────────────
        data["clean_title"] = clean_title
        data["clean_content"] = clean_content
        try:
            translated = translate_article(data)
            article.title_en = translated.get("title_en")
            article.content_en = translated.get("content_en")
            article.original_language = translated.get("detected_language", "en")

            if translated.get("translation_provider") not in ("passthrough", "none"):
                stats["translated"] = stats.get("translated", 0) + 1
        except TranslationError as trans_exc:
            logger.error("Translation failed for article URL %s: %s", url, trans_exc)
            _fail_article(db, article, f"Translation failed: {trans_exc}")
            stats["failed"] = stats.get("failed", 0) + 1
            return

        # ── AI Enrichment (Gemma) ──────────────────────────────────
        enriched = process_ai_enrichment(translated)
        article.summary = enriched.get("summary")
        article.quality_score = enriched.get("quality_score", 0.0)

        if article.summary:
            stats["summarized"] = stats.get("summarized", 0) + 1

        # ── Categorize & Tag ───────────────────────────────────────
        categorised = categorize_article(enriched)
        article.category = categorised.get("category")
        tags = categorised.get("tags", [])
        article.set_tags(tags if isinstance(tags, list) else [])
        title_for_seo = article.title_en or article.raw_title
        article.is_breaking = detect_breaking(
            title_for_seo, article.content_en or article.raw_content or ""
        )
        seo = build_seo_metadata(article.id, title_for_seo, article.summary)
        article.slug = seo["slug"]
        article.meta_description = seo["meta_description"]
        article.og_title = seo["og_title"]
        article.og_description = seo["og_description"]
        article.canonical_url = seo["canonical_url"]

        stats["categorized"] = stats.get("categorized", 0) + 1

        # ── Queue for Review ───────────────────────────────────────
        article.status = ArticleStatus.PENDING_REVIEW
        review_queue_item = ReviewQueue(
            article_id=article.id, status=ReviewStatus.PENDING
        )
        db.add(review_queue_item)

        stats["sent_to_review"] = stats.get("sent_to_review", 0) + 1
        logger.info(
            "Article queued for review: [%s] %s",
            article.category,
            (article.title_en or "")[:80],
        )

    except Exception as exc:
        _fail_article(db, article, str(exc))
        stats["failed"] = stats.get("failed", 0) + 1
        logger.error("Pipeline failed for URL %s: %s", url, exc, exc_info=True)


import time
from app.services.monitoring import log_execution_time

@log_execution_time
def run_pipeline(db: Session, triggered_by: str = "scheduler") -> PipelineRun:
    """Execute the complete news pipeline."""
    with _run_lock:
        start_time = time.perf_counter()
        run = PipelineRun(status=RunStatus.RUNNING)
        db.add(run)
        db.commit()
        db.refresh(run)

        logger.info("Pipeline run #%d started.", run.id)

        stats: dict = {
            "fetched": 0,
            "new_raw": 0,
            "skipped_dedup": 0,
            "translated": 0,
            "summarized": 0,
            "categorized": 0,
            "sent_to_review": 0,
            "failed": 0,
            "source_stats": {},
        }

        try:
            # Collect
            raw_articles, source_stats = collect_all_articles(db)
            stats["fetched"] = len(raw_articles)
            stats["source_stats"] = source_stats
            logger.info("Run #%d: fetched %d articles.", run.id, stats["fetched"])

            # Process
            for raw_dict in raw_articles:
                _process_article(db, raw_dict, stats)
                try:
                    db.commit()
                except Exception as commit_exc:
                    logger.error("Commit failed for article: %s", commit_exc)
                    db.rollback()
                    stats["failed"] = stats.get("failed", 0) + 1

            run.status = RunStatus.PARTIAL if stats["failed"] > 0 else RunStatus.SUCCESS

        except Exception as top_exc:
            db.rollback()
            run.status = RunStatus.FAILED
            run.error_message = str(top_exc)
            logger.error("Pipeline run #%d failed: %s", run.id, top_exc, exc_info=True)

        finally:
            run.finished_at = _utcnow()
            end_time = time.perf_counter()
            run.execution_time_ms = (end_time - start_time) * 1000
            run.set_stats(stats)
            db.commit()

        logger.info(
            "Pipeline run #%d finished [%s] in %.2f ms.",
            run.id,
            run.status,
            run.execution_time_ms,
        )
        return run
