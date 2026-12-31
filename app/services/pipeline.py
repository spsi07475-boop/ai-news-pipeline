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
    record_content_fingerprint,
    record_seen_article,
    remember_seen_keys,
    url_hash,
)
from app.services.summarizer import process_ai_enrichment
from app.services.seo import build_seo_metadata, detect_breaking
from app.services.translator import detect_language
from app.services.monitoring import log_execution_time
from app.services.public_cache import clear_public_news_cache


logger = logging.getLogger(__name__)
_run_lock = Lock()
_wiki_image_cooldown_until: float = 0.0
_WIKI_IMAGE_COOLDOWN_SECONDS: float = 1800.0


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def clear_fallback_image_cooldown() -> None:
    """Reset Wikipedia fallback image API cooldown (useful in tests)."""
    global _wiki_image_cooldown_until
    _wiki_image_cooldown_until = 0.0


def find_fallback_image(title: str) -> str | None:
    """Fetches a relevant fallback image from Wikipedia using the article title."""
    global _wiki_image_cooldown_until
    if not title or title == "Untitled":
        return None
    if time.monotonic() < _wiki_image_cooldown_until:
        return None
    try:
        query = " ".join(re.findall(r"\w+", title)[:4])
        if not query:
            return None
        resp = httpx.get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "format": "json",
                "prop": "pageimages",
                "pithumbsize": 800,
                "generator": "search",
                "gsrsearch": query,
                "gsrlimit": 1,
            },
            headers={
                "User-Agent": "SamayaPatrikaBot/2.0 (https://samayapatrika.app; contact@samayapatrika.app)"
            },
            timeout=5.0,
        )
        resp.raise_for_status()
        data = resp.json()
        pages = data.get("query", {}).get("pages", {})
        if pages:
            page = list(pages.values())[0]
            if "thumbnail" in page:
                return page["thumbnail"]["source"]
    except httpx.HTTPStatusError as exc:
        status_code = exc.response.status_code
        if status_code in (403, 429):
            _wiki_image_cooldown_until = time.monotonic() + _WIKI_IMAGE_COOLDOWN_SECONDS
            logger.warning(
                "Wikipedia fallback image API returned HTTP %d; cooling down for %ds.",
                status_code,
                int(_WIKI_IMAGE_COOLDOWN_SECONDS),
            )
        else:
            logger.warning("Failed to find fallback image for '%s': %s", title, exc)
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
        if article.content_fingerprint and article.content_fingerprint != content_fingerprint(""):
            try:
                record_content_fingerprint(
                    db,
                    article.content_fingerprint,
                    article.id,
                    ArticleStatus.FAILED.value,
                )
            except Exception as exc:
                logger.debug("Failed to update content_fingerprint on article failure: %s", exc)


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

    u_hash = url_hash(url) if url else ""
    doc_ref = db.collection("news_articles").document()
    article = NewsArticle(
        id=doc_ref.id,
        source_id=raw_dict["source_id"],
        url_hash=u_hash or dedup_key,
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
    record_seen_article(db, dedup_key, u_hash, article.id)
    if seen_set is not None:
        seen_set.add(dedup_key)
        if u_hash:
            seen_set.add(u_hash)
    stats["new_raw"] = stats.get("new_raw", 0) + 1

    try:
        data = clean_article(raw_dict)
        clean_content = data.get("clean_content")
        clean_title = data.get("clean_title")

        fp = content_fingerprint(clean_content or clean_title or "")
        article.content_fingerprint = fp
        empty_fp = content_fingerprint("")
        if fp != empty_fp and content_already_seen(
            db, fp, exclude_article_id=article.id, recent_articles=recent_published
        ):
            stats["skipped_dedup"] = stats.get("skipped_dedup", 0) + 1
            article.status = ArticleStatus.REJECTED.value
            article.error_message = "Rejected: Duplicate content"
            doc_ref.update({"content_fingerprint": fp, "status": article.status, "error_message": article.error_message})
            logger.debug("Near-duplicate content flagged: %s", url)
            return

        if fp != empty_fp:
            record_content_fingerprint(db, fp, article.id, ArticleStatus.DRAFT.value)

        data["clean_title"] = clean_title
        data["clean_content"] = clean_content
        detected_language = "kn" if detect_language(f"{clean_title} {clean_content}") == "kn" else "en"
        article.original_language = detected_language
        article.title_en = clean_title if detected_language == "en" else None
        article.content_en = clean_content if detected_language == "en" else None
        if detected_language == "kn":
            article.title_kn = clean_title
            article.content_kn = clean_content
            kn_body = (clean_content or "").strip()
            if len(kn_body) > 280:
                cut = kn_body[:280]
                last_space = cut.rfind(" ")
                if last_space > 140:
                    cut = cut[:last_space]
                article.summary_kn = f"{cut.rstrip('.,;:!? ')}…"
            else:
                article.summary_kn = kn_body or clean_title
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
            if fp != empty_fp:
                record_content_fingerprint(db, fp, article.id, ArticleStatus.REJECTED.value)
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
        if fp != empty_fp:
            record_content_fingerprint(db, fp, article.id, ArticleStatus.PUBLISHED.value)
        stats["auto_published"] = stats.get("auto_published", 0) + 1

        if recent_published is not None:
            recent_published.append({"id": article.id, **article.model_dump()})

        if article.is_breaking and _should_send_auto_breaking(db):
            try:
                from app.routers.admin import send_breaking_notification
                result = send_breaking_notification(db, title_for_seo, article.id)
                if result.get("sent"):
                    db.collection("notification_broadcasts").document(f"auto-{article.id}").set({
                        "id": f"auto-{article.id}",
                        "title": "Samaya Patrika • Breaking News",
                        "body": title_for_seo,
                        "article_id": article.id,
                        "sent_by": "auto-pipeline",
                        "token_count": result.get("token_count", 0),
                        "success_count": result.get("success_count", 0),
                        "failure_count": result.get("failure_count", 0),
                        "created_at": _utcnow(),
                    })
            except Exception as e:
                logger.error("Failed to send automatic breaking notification for %s: %s", article.id, e)
        


    except Exception as exc:
        _fail_article(db, article, str(exc))
        stats["failed"] = stats.get("failed", 0) + 1
        logger.error("Pipeline failed for URL %s: %s", url, exc, exc_info=True)


def _should_send_auto_breaking(db: firestore.Client) -> bool:
    """Rate-limit automatic RSS breaking pushes via cooldown and hourly cap."""
    if not getattr(settings, "auto_push_breaking", True):
        return False
    now = datetime.now(timezone.utc)
    cooldown = max(int(getattr(settings, "breaking_push_cooldown_seconds", 1800)), 0)
    max_per_hour = max(int(getattr(settings, "breaking_push_max_per_hour", 3)), 0)
    if max_per_hour == 0:
        return False
    try:
        recent = list(
            db.collection("notification_broadcasts")
            .order_by("created_at", direction=firestore.Query.DESCENDING)
            .limit(max(max_per_hour, 5))
            .stream()
        )
        sent_last_hour = 0
        for doc in recent:
            created = (doc.to_dict() or {}).get("created_at")
            if not isinstance(created, datetime):
                continue
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            age = (now - created).total_seconds()
            if cooldown and age < cooldown:
                return False
            if age < 3600:
                sent_last_hour += 1
        return sent_last_hour < max_per_hour
    except Exception as exc:
        logger.warning("Auto-breaking rate limit check failed; skipping push: %s", exc)
        return False


def _published_timestamp(raw_dict: dict) -> float:
    published_at = raw_dict.get("published_at")
    if isinstance(published_at, datetime):
        if published_at.tzinfo is None:
            published_at = published_at.replace(tzinfo=timezone.utc)
        return published_at.timestamp()
    return 0.0


_LOCAL_COASTAL_TERMS = (
    "mangaluru", "mangalore", "udupi", "dakshina kannada", "karavali",
    "coastal karnataka", "manipal", "malpe", "kundapura", "karkala",
    "bantwal", "puttur", "sullia", "belthangady", "beltangady",
    "moodbidri", "moodabidri", "surathkal", "mulki", "ullal",
    "kaup", "kapu", "brahmavar", "byndoor", "hebri", "padubidri",
    "kollur", "kateel", "dharmasthala", "kukke", "subrahmanya",
    "subramanya", "deralakatte", "panambur", "vittla", "kasaragod",
    "ಮಂಗಳೂರು", "ಉಡುಪಿ", "ದಕ್ಷಿಣ ಕನ್ನಡ", "ಕರಾವಳಿ", "ಮಣಿಪಾಲ",
    "ಮಲ್ಪೆ", "ಕುಂದಾಪುರ", "ಕಾರ್ಕಳ", "ಬಂಟ್ವಾಳ", "ಪುತ್ತೂರು",
    "ಸುಳ್ಯ", "ಬೆಳ್ತಂಗಡಿ", "ಮೂಡುಬಿದಿರೆ", "ಸುರತ್ಕಲ್", "ಮುಲ್ಕಿ",
    "ಉಳ್ಳಾಲ", "ಕಾಪು", "ಬ್ರಹ್ಮಾವರ", "ಬೈಂದೂರು", "ಹೆಬ್ರಿ",
    "ಪಡುಬಿದ್ರಿ", "ಕೊಲ್ಲೂರು", "ಕಟೀಲು", "ಧರ್ಮಸ್ಥಳ", "ಕುಕ್ಕೆ",
)


def _is_local_coastal_raw(raw_dict: dict) -> bool:
    source_name = str(raw_dict.get("source_name") or "").lower()
    if any(
        local_src in source_name
        for local_src in ("mangaluru", "mangalore", "udupi", "dakshina kannada", "coastaldigest")
    ):
        return True
    url = str(raw_dict.get("original_url") or "").lower()
    if any(
        dom in url
        for dom in (
            "mangalorean.com",
            "coastaldigest.com",
            "cities/mangalore",
            "tv9kannada.com/state/udupi",
            "tv9kannada.com/state/dakshina-kannada",
            "/udupi/",
            "/dakshina-kannada/",
        )
    ):
        return True
    blob = f"{raw_dict.get('raw_title') or ''} {raw_dict.get('raw_content') or ''}".lower()
    return any(term in blob for term in _LOCAL_COASTAL_TERMS)


def _prioritize_and_limit_articles(
    raw_articles: list[dict],
    seen_set: set[str],
    stats: dict,
) -> list[dict]:
    """Filter already-seen items, prioritize breaking & local Mangaluru/Udupi news, and apply cap."""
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
            1 if _is_local_coastal_raw(item) else 0,
            _published_timestamp(item),
        ),
        reverse=True,
    )

    limit = getattr(settings, "max_articles_per_run", 30)
    if limit and limit > 0 and len(unseen) > limit:
        # Reserve up to 10 slots per run for Mangaluru/Udupi/coastal articles so
        # high-volume national feeds never crowd out local stories.
        local_items = [item for item in unseen if _is_local_coastal_raw(item)]
        reserved = local_items[: min(10, limit)]
        reserved_ids = {id(item) for item in reserved}
        remaining = [item for item in unseen if id(item) not in reserved_ids]
        selected = reserved + remaining[: limit - len(reserved)]
        selected.sort(
            key=lambda item: (
                1 if detect_breaking(item.get("raw_title") or "", item.get("raw_content") or "") else 0,
                1 if _is_local_coastal_raw(item) else 0,
                _published_timestamp(item),
            ),
            reverse=True,
        )
        stats["skipped_limit"] = len(unseen) - len(selected)
        return selected
    return unseen


def _extract_warnings_from_health(name: str, health: object) -> list[str]:
    if not isinstance(health, dict):
        return []
    found: list[str] = []
    seen_provs: set[str] = set()

    if isinstance(health.get("warnings"), list):
        found.extend(str(w) for w in health["warnings"] if w)
    if health.get("warning"):
        found.append(str(health["warning"]))

    cooldowns = health.get("cooldowns")
    if isinstance(cooldowns, dict):
        for prov_name, info in cooldowns.items():
            if not isinstance(info, dict):
                continue
            active = info.get("cooldown_active") or info.get("in_cooldown")
            err = info.get("last_error") or info.get("error") or info.get("reason")
            if active or err:
                found.append(f"{name}.{prov_name}: {err or 'in cooldown'}")
                seen_provs.add(prov_name)

    last_errors = health.get("last_errors")
    if isinstance(last_errors, dict):
        for prov_name, err in last_errors.items():
            if err and prov_name not in seen_provs:
                found.append(f"{name}.{prov_name}: {err}")
                seen_provs.add(prov_name)

    providers = health.get("providers")
    if isinstance(providers, dict):
        for prov_name, info in providers.items():
            if prov_name in seen_provs or not isinstance(info, dict):
                continue
            in_cooldown = info.get("in_cooldown") or info.get("cooldown_active")
            err = info.get("last_error") or info.get("error") or info.get("reason")
            if in_cooldown or err:
                found.append(f"{name}.{prov_name}: {err or 'in cooldown'}")
                seen_provs.add(prov_name)

    in_cooldown = health.get("in_cooldown") or health.get("cooldown_active")
    status = health.get("status")
    last_error = health.get("last_error") or health.get("error") or health.get("reason")
    if (in_cooldown or status in ("degraded", "error") or last_error) and not found:
        found.append(f"{name}: {last_error or status or 'in cooldown'}")
    return found


def _collect_provider_warnings() -> list[str]:
    warnings: list[str] = []
    try:
        import app.services.summarizer as summarizer_mod

        fn = getattr(summarizer_mod, "get_summarizer_health", None)
        if callable(fn):
            warnings.extend(_extract_warnings_from_health("summarizer", fn()))
    except Exception as exc:
        logger.debug("Could not inspect summarizer health: %s", exc)

    try:
        import app.services.translator as translator_mod

        fn = getattr(translator_mod, "get_translator_health", None)
        if callable(fn):
            warnings.extend(_extract_warnings_from_health("translator", fn()))
    except Exception as exc:
        logger.debug("Could not inspect translator health: %s", exc)

    return list(dict.fromkeys(warnings))


@log_execution_time
def run_pipeline(
    db: firestore.Client,
    triggered_by: str = "scheduler",
    run_id: str | None = None,
) -> PipelineRun:
    with _run_lock:
        start_time = time.perf_counter()

        run_ref = (
            db.collection("pipeline_runs").document(run_id)
            if run_id
            else db.collection("pipeline_runs").document()
        )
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
            recent_published: list[dict] = []
            if selected_articles:
                try:
                    query = (
                        db.collection("news_articles")
                        .where(filter=firestore.FieldFilter("status", "==", ArticleStatus.PUBLISHED.value))
                        .order_by("published_at", direction=firestore.Query.DESCENDING)
                        .limit(60)
                    )
                    recent_published = [
                        {"id": doc.id, **(doc.to_dict() or {})}
                        for doc in query.stream()
                    ]
                    preseed_keys = set()
                    for item in recent_published:
                        if item.get("dedup_key"):
                            preseed_keys.add(item["dedup_key"])
                        if item.get("url_hash"):
                            preseed_keys.add(item["url_hash"])
                    if preseed_keys:
                        remember_seen_keys(preseed_keys)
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
            provider_warnings = _collect_provider_warnings()
            if provider_warnings:
                stats["provider_warnings"] = provider_warnings
                logger.warning(
                    "Pipeline run #%s provider warnings: %s",
                    run.id,
                    "; ".join(provider_warnings),
                )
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
