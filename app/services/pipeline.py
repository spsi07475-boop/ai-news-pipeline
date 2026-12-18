"""
app/services/pipeline.py
─────────────────────────────────────────────────────────────────────
End-to-end pipeline orchestrator using the new NewsArticle architecture.
"""

import logging
import re
from datetime import datetime, timezone
from threading import Lock
import time
import httpx

from google.cloud import firestore

from app.config import settings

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
    check_semantic_duplicate,
    batch_check_seen_articles,
    url_hash,
)
from app.services.summarizer import process_ai_enrichment
from app.services.seo import build_seo_metadata, detect_breaking
from app.services.translator import detect_language
from app.services.monitoring import log_execution_time
from app.services.public_cache import clear_public_news_cache


logger = logging.getLogger(__name__)
_run_lock = Lock()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def find_fallback_image(title: str) -> str | None:
    """Fetches a relevant fallback image from Wikipedia using the article title."""
    if not title or title == "Untitled":
        return None
    try:
        query = " ".join(re.findall(r'\w+', title)[:4])
        url = f"https://en.wikipedia.org/w/api.php?action=query&format=json&prop=pageimages&pithumbsize=800&generator=search&gsrsearch={query}&gsrlimit=1"
        resp = httpx.get(url, timeout=5.0)
        resp.raise_for_status()
        data = resp.json()
        pages = data.get("query", {}).get("pages", {})
        if pages:
            page = list(pages.values())[0]
            if "thumbnail" in page:
                return page["thumbnail"]["source"]
    except Exception as exc:
        logger.warning("Failed to find fallback image for '%s': %s", title, exc)
    return None


def _fail_article(db: firestore.Client, article: NewsArticle, error: str) -> None:
    article.status = ArticleStatus.FAILED.value
    article.error_message = error
    article.updated_at = _utcnow()
    if article.id:
        db.collection("news_articles").document(article.id).update({
            "status": article.status,
            "error_message": article.error_message,
            "updated_at": article.updated_at
        })


def _process_article(
    db: firestore.Client,
    raw_dict: dict,
    stats: dict,
    seen_set: set[str] = None,
    recent_published: list[dict] | None = None,
) -> None:
    url = raw_dict.get("original_url", "")
    dedup_key = article_dedup_key(raw_dict)

    is_dup = False
    if seen_set is not None:
        is_dup = (dedup_key in seen_set) or (url_hash(url) in seen_set)
    else:
        is_dup = article_already_seen(db, raw_dict)

    if is_dup:
        stats["skipped_dedup"] = stats.get("skipped_dedup", 0) + 1
        logger.debug("Skipped duplicate article: url=%s dedup_key=%s", url, dedup_key)
        return

    doc_ref = db.collection("news_articles").document()
    article = NewsArticle(
        id=doc_ref.id,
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
        status=ArticleStatus.DRAFT.value,
    )
    doc_ref.set(article.model_dump(exclude={"id"}))
    stats["new_raw"] = stats.get("new_raw", 0) + 1

    try:
        data = clean_article(raw_dict)
        clean_content = data.get("clean_content")
        clean_title = data.get("clean_title")

        fp = content_fingerprint(clean_content or clean_title or "")
        article.content_fingerprint = fp
        empty_fp = content_fingerprint("")
        if fp != empty_fp and content_already_seen(db, fp, exclude_article_id=article.id):
            stats["skipped_dedup"] = stats.get("skipped_dedup", 0) + 1
            article.status = ArticleStatus.REJECTED.value
            article.error_message = "Rejected: Duplicate content"
            doc_ref.update({"content_fingerprint": fp, "status": article.status, "error_message": article.error_message})
            logger.debug("Near-duplicate content flagged: %s", url)
            return

        data["clean_title"] = clean_title
        data["clean_content"] = clean_content
        detected_language = "kn" if detect_language(f"{clean_title} {clean_content}") == "kn" else "en"
        article.original_language = detected_language
        article.title_en = clean_title if detected_language == "en" else None
        article.content_en = clean_content if detected_language == "en" else None
        translated = {
            **data,
            "title_en": article.title_en,
            "content_en": article.content_en,
            "detected_language": detected_language,
            "translation_provider": "none",
        }

        # Semantic check (cross-source deduplication)
        is_sem_dup, matching_title = check_semantic_duplicate(
            db,
            article.title_en or article.raw_title,
            existing_articles=recent_published
        )
        if is_sem_dup:
            stats["skipped_dedup"] = stats.get("skipped_dedup", 0) + 1
            article.status = ArticleStatus.REJECTED.value
            article.error_message = f"Rejected: Semantic duplicate of '{matching_title}'"
            doc_ref.update({"status": article.status, "error_message": article.error_message})
            logger.info("Semantic duplicate detected: '%s' matches existing '%s'", article.title_en or article.raw_title, matching_title)
            return

        if detected_language == "kn":
            try:
                from app.services.translator import translate_article
                translated = translate_article(translated)
                article.title_en = translated.get("title_en")
                article.content_en = translated.get("content_en")
                stats["translated"] = stats.get("translated", 0) + 1
            except Exception as e:
                logger.error("Failed to translate Kannada article: %s", e)

        enriched = process_ai_enrichment(translated)
        article.summary = enriched.get("summary")
        article.quality_score = enriched.get("quality_score", 0.0)

        if article.summary:
            stats["summarized"] = stats.get("summarized", 0) + 1

        categorised = categorize_article(enriched)
        article.category = categorised.get("category")
        tags = categorised.get("tags", [])
        article.tags = tags if isinstance(tags, list) else []
        title_for_seo = article.title_en or article.raw_title
        
        # Priority Logic
        cat = article.category or ""
        if cat in ["Local Mangalore News", "Local Udupi News"]:
            article.priority = 1
        elif cat in ["National Politics", "State Politics", "Politics"]:
            article.priority = 2
        elif cat in ["World", "International Affairs", "Geopolitics"]:
            article.priority = 3
        else:
            article.priority = 4
            
        if not article.image_url:
            article.image_url = find_fallback_image(title_for_seo)
        
        # Determine breaking news
        is_breaking_cat = article.category == "Breaking News"
        is_breaking_detected = detect_breaking(title_for_seo, article.content_en or article.raw_content or "")
        article.is_breaking = is_breaking_cat or is_breaking_detected
        
        seo = build_seo_metadata(article.id, title_for_seo, article.summary)
        article.slug = seo["slug"]
        article.meta_description = seo["meta_description"]
        article.og_title = seo["og_title"]
        article.og_description = seo["og_description"]
        article.canonical_url = seo["canonical_url"]

        stats["categorized"] = stats.get("categorized", 0) + 1

        # Direct publishing workflow - bypasses review queue for all articles
        article.status = ArticleStatus.PUBLISHED.value
        article.published_at = _utcnow()
        doc_ref.set(article.model_dump(exclude={"id"}))
        stats["auto_published"] = stats.get("auto_published", 0) + 1

        if recent_published is not None:
            recent_published.append(article.model_dump())

        if article.is_breaking:
            try:
                from app.routers.admin import send_breaking_notification
                send_breaking_notification(db, title_for_seo, article.id)
            except Exception as e:
                logger.error("Failed to send automatic breaking notification for %s: %s", article.id, e)
        


    except Exception as exc:
        _fail_article(db, article, str(exc))
        stats["failed"] = stats.get("failed", 0) + 1
        logger.error("Pipeline failed for URL %s: %s", url, exc, exc_info=True)


def _published_timestamp(raw_dict: dict) -> float:
    published_at = raw_dict.get("published_at")
    if isinstance(published_at, datetime):
        if published_at.tzinfo is None:
            published_at = published_at.replace(tzinfo=timezone.utc)
        return published_at.timestamp()
    return 0.0


def _prioritize_and_limit_articles(
    raw_articles: list[dict],
    seen_set: set[str],
    stats: dict,
) -> list[dict]:
    """Filter already-seen items, sort breaking news first, and apply the per-run cap."""
    unseen: list[dict] = []
    batch_seen: set[str] = set()

    for raw_dict in raw_articles:
        url = raw_dict.get("original_url", "")
        dedup_key = article_dedup_key(raw_dict)
        u_hash = url_hash(url)
        if dedup_key in seen_set or u_hash in seen_set or dedup_key in batch_seen or u_hash in batch_seen:
            stats["skipped_dedup"] = stats.get("skipped_dedup", 0) + 1
            continue
        batch_seen.add(dedup_key)
        batch_seen.add(u_hash)
        unseen.append(raw_dict)

    unseen.sort(
        key=lambda item: (
            1 if detect_breaking(item.get("raw_title") or "", item.get("raw_content") or "") else 0,
            _published_timestamp(item),
        ),
        reverse=True,
    )

    limit = getattr(settings, "max_articles_per_run", 30)
    if limit and limit > 0 and len(unseen) > limit:
        stats["skipped_limit"] = len(unseen) - limit
        return unseen[:limit]
    return unseen


@log_execution_time
def run_pipeline(db: firestore.Client, triggered_by: str = "scheduler") -> PipelineRun:
    with _run_lock:
        start_time = time.perf_counter()
        
        run_ref = db.collection("pipeline_runs").document()
        run = PipelineRun(id=run_ref.id, status=RunStatus.RUNNING.value)
        run_ref.set(run.model_dump(exclude={"id"}))

        logger.info("Pipeline run #%s started.", run.id)

        stats: dict = {
            "fetched": 0,
            "new_raw": 0,
            "skipped_dedup": 0,
            "translated": 0,
            "summarized": 0,
            "categorized": 0,
            "sent_to_review": 0,
            "auto_published": 0,
            "failed": 0,
            "source_stats": {},
        }

        try:
            raw_articles, source_stats = collect_all_articles(db)
            stats["fetched"] = len(raw_articles)
            stats["source_stats"] = source_stats
            logger.info("Run #%s: fetched %d articles.", run.id, stats["fetched"])

            # Batch check duplicate articles to optimize Firestore read units
            seen_set = batch_check_seen_articles(db, raw_articles)
            selected_articles = _prioritize_and_limit_articles(raw_articles, seen_set, stats)

            # Pre-fetch recent published articles once to optimize semantic checks
            recent_published = []
            if selected_articles:
                try:
                    query = (
                        db.collection("news_articles")
                        .where(filter=firestore.FieldFilter("status", "==", ArticleStatus.PUBLISHED.value))
                        .limit(100)
                    )
                    recent_published = [doc.to_dict() for doc in query.stream()]
                except Exception as e:
                    logger.error("Failed to pre-fetch published articles for semantic check: %s", e)

            for raw_dict in selected_articles:
                _process_article(db, raw_dict, stats, seen_set, recent_published)

            run.status = RunStatus.PARTIAL.value if stats["failed"] > 0 else RunStatus.SUCCESS.value

        except Exception as top_exc:
            run.status = RunStatus.FAILED.value
            run.error_message = str(top_exc)
            logger.error("Pipeline run #%s failed: %s", run.id, top_exc, exc_info=True)

        finally:
            run.finished_at = _utcnow()
            end_time = time.perf_counter()
            run.execution_time_ms = (end_time - start_time) * 1000
            run.stats = stats
            run_ref.set(run.model_dump(exclude={"id"}))

        logger.info(
            "Pipeline run #%s finished [%s] in %.2f ms.",
            run.id,
            run.status,
            run.execution_time_ms,
        )
        if stats.get("auto_published", 0) > 0:
            clear_public_news_cache()
        return run
