"""
app/routers/news.py
─────────────────────────────────────────────────────────────────────
Public-facing news endpoints (the website-facing API) using Firestore.
"""

import logging
import hashlib
import re
import threading
from datetime import datetime, timezone
from time import time
from zoneinfo import ZoneInfo
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, TimeoutError as QueryTimeoutError

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from google.api_core.exceptions import GoogleAPICallError
from google.cloud import firestore
from app.database import get_db, query_to_list_with_timeout
from app.models import ArticleStatus, NewsArticle, NewsSource
from app.schemas import NewsArticleDetail, NewsArticleSummary, PaginatedNews
from app.services.firestore_utils import model_from_doc
from app.services.public_cache import get_public_cache, set_public_cache
from app.services.maintenance import article_news_datetime, live_news_cutoff
from app.services.collector import DEFAULT_FEEDS, _fetch_feed
from app.services.categorizer import categorize_article
from app.services.cleaner import clean_text
from app.services.dedup import deduplicate_articles
from app.services.seo import detect_breaking
from app.services.translator import detect_language
from app.config import settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/news", tags=["News (Public)"])
_sources_cache: tuple[float, dict[str, NewsSource]] | None = None


def _empty_page(page: int, page_size: int) -> PaginatedNews:
    return PaginatedNews(total=0, page=page, page_size=page_size, items=[])


_live_feed_cache: tuple[float, list[NewsArticle], dict[str, NewsSource]] | None = None
_LIVE_FEED_CACHE_SECONDS = 600
_live_feed_lock = threading.Lock()
_firestore_cooldown_until: float = 0.0
_FIRESTORE_COOLDOWN_SECONDS = 60
_snapshot_lock = threading.Lock()
_SNAPSHOT_CACHE_KEY = "news:snapshot:published"
_SOURCES_CACHE_KEY = "news:sources"
_MISSING_SLUG_TTL_SECONDS = 300
_MISSING_SLUG_MAX_ENTRIES = 500
_missing_slugs: dict[str, float] = {}
_missing_slugs_lock = threading.Lock()


def _is_missing_slug_cached(slug: str) -> bool:
    now = time()
    with _missing_slugs_lock:
        expires_at = _missing_slugs.get(slug)
        if expires_at is None:
            return False
        if now >= expires_at:
            _missing_slugs.pop(slug, None)
            return False
        return True


def _cache_missing_slug(slug: str) -> None:
    now = time()
    with _missing_slugs_lock:
        _missing_slugs.pop(slug, None)
        if len(_missing_slugs) >= _MISSING_SLUG_MAX_ENTRIES:
            expired = [k for k, exp in _missing_slugs.items() if now >= exp]
            for k in expired:
                _missing_slugs.pop(k, None)
            while len(_missing_slugs) >= _MISSING_SLUG_MAX_ENTRIES:
                oldest = next(iter(_missing_slugs))
                _missing_slugs.pop(oldest, None)
        _missing_slugs[slug] = now + _MISSING_SLUG_TTL_SECONDS


def _serialize_article_doc(doc) -> dict:
    return model_from_doc(NewsArticle, doc).model_dump(mode="json")


def _serialize_source_doc(doc) -> dict:
    return model_from_doc(NewsSource, doc).model_dump(mode="json")


def _sources_cache_key(db: firestore.Client) -> str:
    return _daily_public_cache_key(f"{_SOURCES_CACHE_KEY}:{id(db)}")


def _get_serialized_sources_map(db: firestore.Client) -> dict[str, dict]:
    cache_key = _sources_cache_key(db)
    cached = get_public_cache(cache_key)
    if isinstance(cached, dict):
        return cached

    snapshot_cached = get_public_cache(_daily_public_cache_key(_SNAPSHOT_CACHE_KEY))
    if isinstance(snapshot_cached, dict) and isinstance(snapshot_cached.get("sources"), dict):
        set_public_cache(cache_key, snapshot_cached["sources"])
        return snapshot_cached["sources"]

    source_docs = query_to_list_with_timeout(db.collection("news_sources"))
    serialized_sources: dict[str, dict] = {}
    for doc in source_docs:
        try:
            serialized_sources[doc.id] = _serialize_source_doc(doc)
        except Exception as doc_exc:
            logger.warning("Skipping malformed source doc %s in snapshot: %s", doc.id, doc_exc)

    set_public_cache(cache_key, serialized_sources)
    return serialized_sources


def _get_published_snapshot(
    db: firestore.Client,
    endpoint: str,
) -> tuple[list[NewsArticle], dict[str, NewsSource]] | None:
    """Fetch a single shared snapshot of recent published articles & sources.

    All public endpoints (feed, homepage, breaking, categories, search,
    article details, and live-status) filter this one snapshot in memory,
    cutting Firestore reads by 90%+ and preventing concurrent cache stampedes.
    """
    global _firestore_cooldown_until, _sources_cache
    scoped_key = _daily_public_cache_key(_SNAPSHOT_CACHE_KEY)

    def _deserialize(payload: dict) -> tuple[list[NewsArticle], dict[str, NewsSource]]:
        articles = [NewsArticle.model_validate(item) for item in payload.get("articles", [])]
        sources = {
            sid: NewsSource.model_validate(sdata)
            for sid, sdata in (payload.get("sources") or {}).items()
        }
        return articles, sources

    cached = get_public_cache(scoped_key)
    if isinstance(cached, dict) and "articles" in cached:
        return _deserialize(cached)

    # Single-flight lock so simultaneous requests only run ONE Firestore query.
    with _snapshot_lock:
        cached = get_public_cache(scoped_key)
        if isinstance(cached, dict) and "articles" in cached:
            return _deserialize(cached)

        if time() < _firestore_cooldown_until:
            stale = get_public_cache(scoped_key, allow_stale=True) or get_public_cache(_SNAPSHOT_CACHE_KEY, allow_stale=True)
            if isinstance(stale, dict) and "articles" in stale:
                return _deserialize(stale)
            return None

        try:
            article_docs = query_to_list_with_timeout(
                db.collection("news_articles")
                .where(filter=firestore.FieldFilter("status", "==", ArticleStatus.PUBLISHED.value))
                .order_by("published_at", direction=firestore.Query.DESCENDING)
                .limit(settings.public_news_query_limit)
            )
            serialized_sources = _get_serialized_sources_map(db)

            serialized_articles = []
            for doc in article_docs:
                try:
                    serialized_articles.append(_serialize_article_doc(doc))
                except Exception as doc_exc:
                    logger.warning("Skipping malformed article doc %s in snapshot: %s", doc.id, doc_exc)

            payload = {
                "articles": serialized_articles,
                "sources": serialized_sources,
            }
            set_public_cache(scoped_key, payload)
            articles, sources = _deserialize(payload)
            _sources_cache = (time(), sources)
            return articles, sources
        except (GoogleAPICallError, QueryTimeoutError, TimeoutError, Exception) as exc:
            _firestore_cooldown_until = time() + _FIRESTORE_COOLDOWN_SECONDS
            _log_firestore_unavailable(endpoint, exc)
            stale = get_public_cache(scoped_key, allow_stale=True) or get_public_cache(_SNAPSHOT_CACHE_KEY, allow_stale=True)
            if isinstance(stale, dict) and "articles" in stale:
                return _deserialize(stale)
            return None


def _select_visible(articles: list[NewsArticle], language: str | None) -> list[NewsArticle]:
    matched = [item for item in articles if _matches_language(item, language)]
    live_matched = [item for item in matched if _is_live_article(item)]
    selected = matched if len(live_matched) < 10 else live_matched
    return deduplicate_articles(selected)


def _log_firestore_unavailable(endpoint: str, exc: Exception) -> None:
    logger.warning("Firestore unavailable for %s: %s", endpoint, exc)


def _daily_public_cache_key(key: str) -> str:
    local_date = datetime.now(ZoneInfo(settings.news_timezone)).date().isoformat()
    return f"{local_date}:{key}"


def _with_public_cache(key: str, endpoint: str, build: Callable[[], object], fallback: Callable[[], object]) -> object:
    global _firestore_cooldown_until
    scoped_key = _daily_public_cache_key(key)
    cached = get_public_cache(scoped_key)
    if cached is not None:
        return cached

    if time() < _firestore_cooldown_until:
        stale = get_public_cache(scoped_key, allow_stale=True) or get_public_cache(key, allow_stale=True)
        if stale is not None:
            if isinstance(stale, dict):
                return {**stale, "warning": "Showing cached news because the database is temporarily unavailable."}
            return stale
        return fallback()

    try:
        return set_public_cache(scoped_key, build())
    except (GoogleAPICallError, QueryTimeoutError, TimeoutError) as exc:
        _firestore_cooldown_until = time() + _FIRESTORE_COOLDOWN_SECONDS
        _log_firestore_unavailable(endpoint, exc)
        stale = get_public_cache(scoped_key, allow_stale=True)
        if stale is None:
            stale = get_public_cache(key, allow_stale=True)
        if stale is not None:
            if isinstance(stale, dict):
                return {**stale, "warning": "Showing cached news because the database is temporarily unavailable."}
            return stale
        return fallback()


def _get_sources_map(db: firestore.Client) -> dict[str, NewsSource]:
    global _sources_cache
    serialized = _get_serialized_sources_map(db)
    sources = {
        sid: NewsSource.model_validate(sdata)
        for sid, sdata in serialized.items()
    }
    _sources_cache = (time(), sources)
    return sources


def _source_published_at(article: NewsArticle):
    return article.original_published_at or article.published_at or article.created_at


def _uploaded_at(article: NewsArticle):
    return article.published_at or article.created_at


def _is_effectively_pinned(article: NewsArticle) -> bool:
    if not getattr(article, "is_pinned", False):
        return False
    pinned_until = getattr(article, "pinned_until", None)
    if pinned_until is None:
        return True
    if pinned_until.tzinfo is None:
        pinned_until = pinned_until.replace(tzinfo=timezone.utc)
    return pinned_until > datetime.now(timezone.utc)


_LOCAL_COASTAL_SOURCES = frozenset({
    "the hindu mangaluru",
    "coastaldigest",
    "mangalorean",
    "tv9 kannada udupi",
    "tv9 kannada dakshina kannada",
})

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


def _is_local_coastal_article(article: NewsArticle) -> bool:
    if (article.category or "") in ("Local Mangalore News", "Local Udupi News"):
        return True
    if (article.source_name or "").strip().lower() in _LOCAL_COASTAL_SOURCES:
        return True
    blob = " ".join(
        str(part or "")
        for part in (
            article.title_en,
            article.title_kn,
            article.raw_title,
            article.summary_en,
            article.summary_kn,
            article.summary,
        )
    ).lower()
    return any(term in blob for term in _LOCAL_COASTAL_TERMS)


def _sort_key(article: NewsArticle, preferred_language: str | None = None):
    latest_time = _uploaded_at(article) or _source_published_at(article)
    timestamp = latest_time.timestamp() if latest_time else 0
    lang_priority = 0
    if preferred_language and _language(article) != preferred_language:
        lang_priority = 1
    pinned_rank = 0 if _is_effectively_pinned(article) else 1
    effective_priority = 1 if pinned_rank == 0 else getattr(article, "priority", 4)
    if pinned_rank == 1 and getattr(article, "is_pinned", False):
        effective_priority = max(effective_priority, 4)
    if _is_local_coastal_article(article):
        effective_priority = min(effective_priority, 1)
    return (pinned_rank, lang_priority, effective_priority, -timestamp)


def _has_kannada_script(text: str | None) -> bool:
    return bool(text) and any("\u0c80" <= c <= "\u0cff" for c in text)


def _language(article: NewsArticle) -> str:
    if str(article.original_language).lower().startswith("kn"):
        return "kn"
    if article.title_kn or _has_kannada_script(article.raw_title) or _has_kannada_script(article.raw_content):
        return "kn"
    return "en"


def _matches_language(article: NewsArticle, language: str | None) -> bool:
    if language == "en":
        return article.title_en is not None
    if language == "kn":
        return article.title_kn is not None or _language(article) == "kn"
    return True


def _is_live_article(article: NewsArticle) -> bool:
    if _is_effectively_pinned(article):
        return True
    return (article_news_datetime(article.model_dump()) or article.created_at) >= live_news_cutoff()


def _visible_articles(docs, language: str | None) -> list[NewsArticle]:
    items = [model_from_doc(NewsArticle, doc) for doc in docs]
    matched = [item for item in items if _matches_language(item, language)]
    
    live_matched = [item for item in matched if _is_live_article(item)]
    selected = matched if len(live_matched) < 10 else live_matched
    return deduplicate_articles(selected)


def _make_kn_snippet(text: str, max_chars: int = 260) -> str:
    cleaned = clean_text(text, max_chars=1000).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    cut = cleaned[:max_chars]
    last_space = cut.rfind(" ")
    if last_space > max_chars // 2:
        cut = cut[:last_space]
    return f"{cut.rstrip('.,;:!? ')}…"


def _display_summary(article: NewsArticle, preferred_language: str | None = None) -> str | None:
    if preferred_language == "kn":
        if article.summary_kn and _has_kannada_script(article.summary_kn):
            return clean_text(article.summary_kn, max_chars=1000)
        if _language(article) == "kn":
            # Only reuse article.summary when it is actually in Kannada script;
            # the pipeline stores an English summary in article.summary after translating.
            if article.summary and _has_kannada_script(article.summary):
                return clean_text(article.summary, max_chars=1000)
            for candidate in (article.content_kn, article.raw_content):
                if candidate and _has_kannada_script(candidate):
                    return _make_kn_snippet(candidate)
    if article.summary_en:
        return clean_text(article.summary_en, max_chars=1000)
    return clean_text(article.summary or "", max_chars=1000)


def _to_summary(article: NewsArticle, source: NewsSource | None, preferred_language: str | None = None) -> NewsArticleSummary:
    original_published_at = article.original_published_at
    source_published_at = _source_published_at(article)
    uploaded_at = _uploaded_at(article)

    has_kn = bool(article.title_kn) or _language(article) == "kn"
    show_kn = (preferred_language == "kn" and has_kn)
    title = clean_text(
        (
            (article.title_kn or article.raw_title)
            if show_kn
            else (article.title_en or article.raw_title or article.title_kn)
        ) or "Untitled",
        max_chars=500,
    )
    summary = _display_summary(article, preferred_language) or ""
    source_name = (article.source_name or (source.name if source else "Unknown")).strip() or "Unknown"
    source_url = article.source_url or article.original_url or ""

    return NewsArticleSummary(
        id=article.id,
        slug=article.slug,
        title=title,
        summary=summary,
        category=article.category,
        tags=article.tags or [],
        image_url=article.image_url,
        author=article.author,
        is_breaking=article.is_breaking,
        language="kn" if show_kn else "en",
        source_name=source_name,
        source_domain=source.domain if source else "unknown",
        source_url=source_url,
        original_url=article.original_url or source_url,
        original_published_at=original_published_at,
        published_at=source_published_at,
        uploaded_at=uploaded_at,
    )


def _plain_text(value: str | None) -> str:
    return clean_text(value or "", max_chars=8000)


def _live_feed_articles() -> tuple[list[NewsArticle], dict[str, NewsSource]]:
    global _live_feed_cache
    if _live_feed_cache and time() - _live_feed_cache[0] <= _LIVE_FEED_CACHE_SECONDS:
        return _live_feed_cache[1], _live_feed_cache[2]

    with _live_feed_lock:
        if _live_feed_cache and time() - _live_feed_cache[0] <= _LIVE_FEED_CACHE_SECONDS:
            return _live_feed_cache[1], _live_feed_cache[2]

        articles: list[NewsArticle] = []
    sources: dict[str, NewsSource] = {}
    now = datetime.now(timezone.utc)

    def _fetch_one(source_data: dict):
        source = NewsSource(
            id=source_data["domain"],
            name=source_data["name"],
            domain=source_data["domain"],
            feed_url=source_data["feed_url"],
        )
        fetched, error = _fetch_feed(source)
        return source, fetched, error

    max_workers = max(1, min(len(DEFAULT_FEEDS), 6))
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        results = list(executor.map(_fetch_one, DEFAULT_FEEDS))

    for source, fetched, error in results:
        sources[source.id] = source
        if error:
            logger.warning("Public live feed fallback failed for %s: %s", source.name, error)
            continue

        for raw in fetched:
            title = clean_text(raw.get("raw_title") or "Untitled", max_chars=500)
            content = raw.get("raw_content") or ""
            summary = _plain_text(content)[:300]
            article_id = hashlib.sha1(str(raw.get("original_url") or title).encode("utf-8")).hexdigest()
            published_at = raw.get("published_at") or now
            detected_lang = (
                "kn"
                if str(raw.get("raw_language") or "").lower().startswith("kn")
                or detect_language(f"{title} {content}") == "kn"
                else "en"
            )
            categorised = categorize_article({
                "raw_title": title,
                "title_en": title if detected_lang == "en" else "",
                "summary": summary,
                "raw_content": content,
            })
            articles.append(NewsArticle(
                id=article_id,
                source_id=source.id,
                source_name=source.name,
                source_url=raw.get("original_url") or source.feed_url,
                url_hash=article_id,
                original_url=raw.get("original_url") or source.feed_url,
                raw_title=title,
                raw_content=content,
                original_language=detected_lang,
                title_en=title if detected_lang == "en" else None,
                content_en=content if detected_lang == "en" else None,
                summary_en=summary if detected_lang == "en" else None,
                title_kn=title if detected_lang == "kn" else None,
                content_kn=content if detected_lang == "kn" else None,
                summary_kn=summary if detected_lang == "kn" else None,
                summary=summary,
                category=categorised.get("category") or "General",
                tags=categorised.get("tags") or [],
                image_url=raw.get("image_url"),
                author=raw.get("author"),
                is_breaking=detect_breaking(title, content),
                status=ArticleStatus.PUBLISHED.value,
                slug=article_id,
                original_published_at=published_at,
                created_at=published_at,
                updated_at=now,
                published_at=published_at,
            ))

    articles.sort(key=lambda a: _sort_key(a, None))
    articles = deduplicate_articles(articles)
    _live_feed_cache = (time(), articles, sources)
    return articles, sources


def _fallback_published_page(page: int, page_size: int, language: str | None) -> PaginatedNews:
    articles, sources = _live_feed_articles()
    visible = [item for item in articles if _matches_language(item, language)]
    start = (page - 1) * page_size
    end = start + page_size
    return PaginatedNews(
        total=len(visible),
        page=page,
        page_size=page_size,
        items=[_to_summary(a, sources.get(a.source_id), language) for a in visible[start:end]],
    )


def _fallback_homepage(language: str | None) -> dict:
    articles, sources = _live_feed_articles()
    visible = [item for item in articles if _matches_language(item, language)]
    breaking = [item for item in visible if item.is_breaking][:20]
    latest = [item for item in visible if not item.is_breaking][:40]
    return {
        "breaking": [_to_summary(a, sources.get(a.source_id), language) for a in breaking],
        "latest": [_to_summary(a, sources.get(a.source_id), language) for a in latest],
        "warning": "Showing live news feeds because the database is temporarily unavailable.",
    }


def _fallback_breaking_page(page: int, page_size: int, language: str | None) -> PaginatedNews:
    articles, sources = _live_feed_articles()
    visible = [item for item in articles if item.is_breaking and _matches_language(item, language)]
    start = (page - 1) * page_size
    end = start + page_size
    return PaginatedNews(
        total=len(visible),
        page=page,
        page_size=page_size,
        items=[_to_summary(a, sources.get(a.source_id), language) for a in visible[start:end]],
    )


def _fallback_category_page(
    target_category: str,
    page: int,
    page_size: int,
    language: str | None,
) -> PaginatedNews:
    articles, sources = _live_feed_articles()
    target = target_category.lower()
    visible = [
        item
        for item in articles
        if (item.category or "General").lower() == target and _matches_language(item, language)
    ]
    start = (page - 1) * page_size
    end = start + page_size
    return PaginatedNews(
        total=len(visible),
        page=page,
        page_size=page_size,
        items=[_to_summary(a, sources.get(a.source_id), language) for a in visible[start:end]],
    )


@router.get(
    "/",
    response_model=PaginatedNews,
    summary="List all published news articles",
)
def list_published(
    response: Response,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    language: str | None = Query(default=None, pattern="^(en|kn)$"),
    db: firestore.Client = Depends(get_db),
) -> PaginatedNews:
    response.headers["Cache-Control"] = "public, max-age=120, stale-while-revalidate=600"
    snapshot = _get_published_snapshot(db, "list_published")
    if snapshot is None:
        return _fallback_published_page(page, page_size, language)

    articles, sources = snapshot
    all_items = _select_visible(articles, language)
    all_items.sort(key=lambda a: _sort_key(a, language))

    total = len(all_items)
    start = (page - 1) * page_size
    end = start + page_size
    items = all_items[start:end]

    return PaginatedNews(
        total=total,
        page=page,
        page_size=page_size,
        items=[_to_summary(a, sources.get(a.source_id), language) for a in items],
    )


@router.get(
    "/homepage",
    summary="Curated homepage payload",
)
def get_homepage(
    response: Response,
    language: str | None = Query(default=None, pattern="^(en|kn)$"),
    db: firestore.Client = Depends(get_db),
) -> dict:
    response.headers["Cache-Control"] = "public, max-age=120, stale-while-revalidate=600"
    snapshot = _get_published_snapshot(db, "get_homepage")
    if snapshot is None:
        return _fallback_homepage(language)

    articles, sources = snapshot
    visible = _select_visible(articles, language)
    breaking = [item for item in visible if item.is_breaking]
    breaking.sort(key=lambda a: _sort_key(a, language))
    breaking = breaking[:20]

    latest = [item for item in visible if not item.is_breaking]
    latest.sort(key=lambda a: _sort_key(a, language))
    latest = latest[:40]

    return {
        "breaking": [_to_summary(a, sources.get(a.source_id), language) for a in breaking],
        "latest": [_to_summary(a, sources.get(a.source_id), language) for a in latest],
    }


@router.get(
    "/breaking",
    response_model=PaginatedNews,
    summary="List breaking news",
)
def list_breaking(
    response: Response,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    language: str | None = Query(default=None, pattern="^(en|kn)$"),
    db: firestore.Client = Depends(get_db),
) -> PaginatedNews:
    response.headers["Cache-Control"] = "public, max-age=120, stale-while-revalidate=600"
    snapshot = _get_published_snapshot(db, "list_breaking")
    if snapshot is None:
        return _fallback_breaking_page(page, page_size, language)

    articles, sources = snapshot
    breaking_only = [item for item in articles if item.is_breaking]
    all_items = _select_visible(breaking_only, language)
    all_items.sort(key=lambda a: _sort_key(a, language))

    total = len(all_items)
    start = (page - 1) * page_size
    end = start + page_size
    items = all_items[start:end]

    return PaginatedNews(
        total=total,
        page=page,
        page_size=page_size,
        items=[_to_summary(a, sources.get(a.source_id), language) for a in items],
    )


@router.get(
    "/category/{category}",
    response_model=PaginatedNews,
    summary="List news by category",
)
def list_category(
    category: str,
    response: Response,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    language: str | None = Query(default=None, pattern="^(en|kn)$"),
    db: firestore.Client = Depends(get_db),
) -> PaginatedNews:
    response.headers["Cache-Control"] = "public, max-age=60, stale-while-revalidate=300"
    cat_param = category.strip().lower()
    
    # Map common category shorthand keys to allowed database categories
    cat_mapping = {
        "politics": "Politics",
        "world": "World",
        "karnataka": "Local Karnataka News",
        "udupi": "Local Udupi News",
        "mangalore": "Local Mangalore News",
        "mangaluru": "Local Mangalore News",
        "technology": "Technology",
        "health": "Health",
        "sports": "Sports",
        "business": "Business",
        "education": "Education",
        "entertainment": "Entertainment",
        "general": "General",
        "breaking": "Breaking News",
    }
    
    target_category = cat_mapping.get(cat_param) or category.title()

    snapshot = _get_published_snapshot(db, "list_category")
    if snapshot is None:
        return _fallback_category_page(target_category, page, page_size, language)

    articles, sources = snapshot
    target_lower = target_category.lower()
    cat_articles = [item for item in articles if (item.category or "General").lower() == target_lower]
    all_items = _select_visible(cat_articles, language)
    all_items.sort(key=lambda a: _sort_key(a, language))

    total = len(all_items)
    start = (page - 1) * page_size
    end = start + page_size
    items = all_items[start:end]

    return PaginatedNews(
        total=total,
        page=page,
        page_size=page_size,
        items=[_to_summary(a, sources.get(a.source_id), language) for a in items],
    )


@router.get(
    "/search",
    response_model=PaginatedNews,
    summary="Search news articles",
)
def search_news(
    response: Response,
    q: str = Query(..., min_length=2, max_length=120),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    language: str | None = Query(default=None, pattern="^(en|kn)$"),
    db: firestore.Client = Depends(get_db),
) -> PaginatedNews:
    response.headers["Cache-Control"] = "public, max-age=120, stale-while-revalidate=600"
    snapshot = _get_published_snapshot(db, "search_news")
    if snapshot is None:
        return _fallback_published_page(page, page_size, language)

    articles, sources = snapshot
    q_lower = q.lower()
    matched_items = []
    for article in articles:
        if (
            q_lower in str(article.title_en or "").lower()
            or q_lower in str(article.title_kn or "").lower()
            or q_lower in str(article.raw_title or "").lower()
            or q_lower in str(article.content_en or "").lower()
            or q_lower in str(article.content_kn or "").lower()
            or q_lower in str(article.raw_content or "").lower()
            or q_lower in str(article.summary_kn or "").lower()
            or q_lower in str(article.summary or "").lower()
        ):
            if _matches_language(article, language) and _is_live_article(article):
                matched_items.append(article)

    matched_items.sort(key=lambda a: _sort_key(a, language))

    total = len(matched_items)
    start = (page - 1) * page_size
    end = start + page_size
    items = matched_items[start:end]

    return PaginatedNews(
        total=total,
        page=page,
        page_size=page_size,
        items=[_to_summary(a, sources.get(a.source_id), language) for a in items],
    )


def _to_detail(article: NewsArticle, source: NewsSource | None, language: str | None = None) -> NewsArticleDetail:
    original_published_at = article.original_published_at
    source_published_at = _source_published_at(article)
    uploaded_at = _uploaded_at(article)

    has_kn = bool(article.title_kn) or _language(article) == "kn"
    show_kn = (language == "kn" and has_kn)
    title = clean_text(
        (
            (article.title_kn or article.raw_title)
            if show_kn
            else (article.title_en or article.raw_title or article.title_kn)
        ) or "Untitled",
        max_chars=500,
    )
    content = clean_text(
        (
            (article.content_kn or article.raw_content)
            if show_kn
            else (article.content_en or article.raw_content or article.content_kn)
        ) or "",
        max_chars=50_000,
    )
    summary = _display_summary(article, language) or ""
    source_name = (article.source_name or (source.name if source else "Unknown")).strip() or "Unknown"
    source_url = article.source_url or article.original_url or ""

    return NewsArticleDetail(
        id=article.id,
        slug=article.slug,
        title=title,
        content=content,
        summary=summary,
        category=article.category,
        tags=article.tags or [],
        image_url=article.image_url,
        author=article.author,
        is_breaking=article.is_breaking,
        language="kn" if show_kn else "en",
        source_name=source_name,
        source_domain=source.domain if source else "unknown",
        source_url=source_url,
        original_url=article.original_url or source_url,
        original_published_at=original_published_at,
        published_at=source_published_at,
        uploaded_at=uploaded_at,
        meta_description=article.meta_description,
        og_title=article.og_title,
        og_description=article.og_description,
        canonical_url=article.canonical_url,
    )


def _fallback_article_by_slug(slug: str, language: str | None) -> NewsArticleDetail | None:
    articles, sources = _live_feed_articles()
    for article in articles:
        if article.slug == slug or article.id == slug:
            return _to_detail(article, sources.get(article.source_id), language)
    return None


@router.get(
    "/article/{slug}",
    response_model=NewsArticleDetail,
    summary="Get a single published article by slug",
)
def get_article_by_slug(
    slug: str,
    response: Response,
    language: str | None = Query(default=None, pattern="^(en|kn)$"),
    db: firestore.Client = Depends(get_db),
) -> NewsArticleDetail:
    response.headers["Cache-Control"] = "public, max-age=180, stale-while-revalidate=600"
    snapshot = _get_published_snapshot(db, "get_article_by_slug")
    if snapshot is not None:
        articles, sources = snapshot
        for article in articles:
            if article.slug == slug or article.id == slug:
                if not _is_live_article(article):
                    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="This article has moved to the archive.")
                return _to_detail(article, sources.get(article.source_id), language)

    if _is_missing_slug_cached(slug):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Article '{slug}' not found.",
        )

    def build() -> NewsArticleDetail:
        docs = query_to_list_with_timeout(db.collection("news_articles").where(filter=firestore.FieldFilter("slug", "==", slug)).where(filter=firestore.FieldFilter("status", "==", ArticleStatus.PUBLISHED.value)).limit(1))
        
        if not docs:
            _cache_missing_slug(slug)
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Article '{slug}' not found.",
            )
            
        article = model_from_doc(NewsArticle, docs[0])
        if not _is_live_article(article):
            _cache_missing_slug(slug)
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="This article has moved to the archive.")
        sources = _get_sources_map(db)
        return _to_detail(article, sources.get(article.source_id), language)

    result = _with_public_cache(
        f"news:article:{slug}:{language or 'all'}",
        "get_article_by_slug",
        build,
        lambda: _fallback_article_by_slug(slug, language),
    )
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="News database is temporarily unavailable.",
        )
    return result


@router.get(
    "/live-status",
    summary="Lightweight live-status poll for the user app (no auth required)",
)
def get_live_status(response: Response, db: firestore.Client = Depends(get_db)) -> dict:
    """
    Returns the latest published article's timestamp and current breaking-news count.
    Computed directly from the shared published snapshot so polling costs ZERO
    extra Firestore reads.
    """
    response.headers["Cache-Control"] = "public, max-age=60, stale-while-revalidate=120"
    snapshot = _get_published_snapshot(db, "live_status")
    if snapshot is None:
        return {
            "latest_updated_at": datetime.now(timezone.utc).isoformat(),
            "breaking_count": _fallback_breaking_page(1, 100, None).total,
            "total_articles": _fallback_published_page(1, 100, None).total,
        }

    articles, _ = snapshot
    latest_dt = None
    breaking_count = 0
    for article in articles:
        if article.is_breaking:
            breaking_count += 1
        candidate = article.updated_at or article.published_at or article.created_at
        if candidate and (latest_dt is None or candidate > latest_dt):
            latest_dt = candidate

    return {
        "latest_updated_at": latest_dt.isoformat() if latest_dt else None,
        "breaking_count": breaking_count,
        "total_articles": len(articles),
    }
