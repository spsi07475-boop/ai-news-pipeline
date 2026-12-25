"""
app/routers/news.py
─────────────────────────────────────────────────────────────────────
Public-facing news endpoints (the website-facing API) using Firestore.
"""

import logging
import hashlib
import re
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
_firestore_cooldown_until: float = 0.0
_FIRESTORE_COOLDOWN_SECONDS = 60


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
    if _sources_cache:
        cached_at, sources = _sources_cache
        if time() - cached_at <= max(settings.public_news_cache_ttl_seconds, 0):
            return sources

    sources = {}
    docs = query_to_list_with_timeout(db.collection("news_sources"))
    for doc in docs:
        sources[doc.id] = model_from_doc(NewsSource, doc)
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


def _display_summary(article: NewsArticle, preferred_language: str | None = None) -> str | None:
    if preferred_language == "kn":
        if article.summary_kn:
            return clean_text(article.summary_kn, max_chars=1000)
        if _language(article) == "kn":
            if article.summary:
                return clean_text(article.summary, max_chars=1000)
            text = clean_text(article.content_kn or article.raw_content or "", max_chars=1000).strip()
            return f"{text[:240].rstrip()}…" if len(text) > 240 else text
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
    response.headers["Cache-Control"] = "public, max-age=60, stale-while-revalidate=300"
    def build() -> PaginatedNews:
        query = db.collection("news_articles").where(filter=firestore.FieldFilter("status", "==", ArticleStatus.PUBLISHED.value)).order_by("published_at", direction=firestore.Query.DESCENDING).limit(settings.public_news_query_limit)
        
        docs = query_to_list_with_timeout(query)
        all_items = _visible_articles(docs, language)
        all_items.sort(key=lambda a: _sort_key(a, language))
        
        total = len(all_items)
        start = (page - 1) * page_size
        end = start + page_size
        items = all_items[start:end]
        
        sources = _get_sources_map(db)

        return PaginatedNews(
            total=total,
            page=page,
            page_size=page_size,
            items=[_to_summary(a, sources.get(a.source_id), language) for a in items],
        )

    return _with_public_cache(
        f"news:list:{page}:{page_size}:{language or 'all'}",
        "list_published",
        build,
        lambda: _fallback_published_page(page, page_size, language),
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
    response.headers["Cache-Control"] = "public, max-age=60, stale-while-revalidate=300"
    def build() -> dict:
        sources = _get_sources_map(db)

        # One bounded article query is noticeably faster on a cold Render/
        # Firestore connection than separate breaking and latest queries.
        docs = query_to_list_with_timeout(
            db.collection("news_articles")
            .where(filter=firestore.FieldFilter("status", "==", ArticleStatus.PUBLISHED.value))
            .order_by("published_at", direction=firestore.Query.DESCENDING)
            .limit(80)
        )
        visible = _visible_articles(docs, language)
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

    return _with_public_cache(
        f"news:homepage:{language or 'all'}",
        "get_homepage",
        build,
        lambda: _fallback_homepage(language),
    )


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
    response.headers["Cache-Control"] = "public, max-age=60, stale-while-revalidate=300"
    def build() -> PaginatedNews:
        query = db.collection("news_articles").where(filter=firestore.FieldFilter("status", "==", ArticleStatus.PUBLISHED.value)).where(filter=firestore.FieldFilter("is_breaking", "==", True)).order_by("published_at", direction=firestore.Query.DESCENDING).limit(settings.public_news_query_limit)
        
        docs = query_to_list_with_timeout(query)
        all_items = _visible_articles(docs, language)
        all_items.sort(key=lambda a: _sort_key(a, language))
        
        total = len(all_items)
        start = (page - 1) * page_size
        end = start + page_size
        items = all_items[start:end]
        
        sources = _get_sources_map(db)

        return PaginatedNews(
            total=total,
            page=page,
            page_size=page_size,
            items=[_to_summary(a, sources.get(a.source_id), language) for a in items],
        )

    return _with_public_cache(
        f"news:breaking:{page}:{page_size}:{language or 'all'}",
        "list_breaking",
        build,
        lambda: _fallback_breaking_page(page, page_size, language),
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

    def build() -> PaginatedNews:
        query = db.collection("news_articles").where(filter=firestore.FieldFilter("status", "==", ArticleStatus.PUBLISHED.value)).where(filter=firestore.FieldFilter("category", "==", target_category)).order_by("published_at", direction=firestore.Query.DESCENDING).limit(settings.public_news_query_limit)
        
        docs = query_to_list_with_timeout(query)
        all_items = _visible_articles(docs, language)
        all_items.sort(key=lambda a: _sort_key(a, language))
        
        total = len(all_items)
        start = (page - 1) * page_size
        end = start + page_size
        items = all_items[start:end]
        
        sources = _get_sources_map(db)

        return PaginatedNews(
            total=total,
            page=page,
            page_size=page_size,
            items=[_to_summary(a, sources.get(a.source_id), language) for a in items],
        )

    return _with_public_cache(
        f"news:category:{cat_param}:{page}:{page_size}:{language or 'all'}",
        "list_category",
        build,
        lambda: _fallback_category_page(target_category, page, page_size, language),
    )


@router.get(
    "/search",
    response_model=PaginatedNews,
    summary="Search news articles",
)
def search_news(
    response: Response,
    q: str = Query(..., min_length=2),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    language: str | None = Query(default=None, pattern="^(en|kn)$"),
    db: firestore.Client = Depends(get_db),
) -> PaginatedNews:
    response.headers["Cache-Control"] = "public, max-age=60, stale-while-revalidate=300"
    def build() -> PaginatedNews:
        # Firestore doesn't support full-text search out of the box, filtering in memory for demo
        docs = query_to_list_with_timeout(db.collection("news_articles").where(filter=firestore.FieldFilter("status", "==", ArticleStatus.PUBLISHED.value)).order_by("published_at", direction=firestore.Query.DESCENDING).limit(settings.public_news_query_limit))
        
        q_lower = q.lower()
        matched_items = []
        for doc in docs:
            data = doc.to_dict() or {}
            if (
                q_lower in str(data.get("title_en", "")).lower() or
                q_lower in str(data.get("title_kn", "")).lower() or
                q_lower in str(data.get("raw_title", "")).lower() or
                q_lower in str(data.get("content_en", "")).lower() or
                q_lower in str(data.get("content_kn", "")).lower() or
                q_lower in str(data.get("raw_content", "")).lower() or
                q_lower in str(data.get("summary_kn", "")).lower() or
                q_lower in str(data.get("summary", "")).lower()
            ):
                article = model_from_doc(NewsArticle, doc)
                if _matches_language(article, language) and _is_live_article(article):
                    matched_items.append(article)
                
        matched_items.sort(key=lambda a: _sort_key(a, language))
        
        total = len(matched_items)
        start = (page - 1) * page_size
        end = start + page_size
        items = matched_items[start:end]
        
        sources = _get_sources_map(db)

        return PaginatedNews(
            total=total,
            page=page,
            page_size=page_size,
            items=[_to_summary(a, sources.get(a.source_id), language) for a in items],
        )

    return _with_public_cache(
        f"news:search:{q.lower()}:{page}:{page_size}:{language or 'all'}",
        "search_news",
        build,
        lambda: _fallback_published_page(page, page_size, language),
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
    response.headers["Cache-Control"] = "public, max-age=120, stale-while-revalidate=600"
    def build() -> NewsArticleDetail:
        docs = query_to_list_with_timeout(db.collection("news_articles").where(filter=firestore.FieldFilter("slug", "==", slug)).where(filter=firestore.FieldFilter("status", "==", ArticleStatus.PUBLISHED.value)).limit(1))
        
        if not docs:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Article '{slug}' not found.",
            )
            
        article = model_from_doc(NewsArticle, docs[0])
        if not _is_live_article(article):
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
    response.headers["Cache-Control"] = "public, max-age=15, stale-while-revalidate=30"
    """
    Returns the latest published article's timestamp and current breaking-news count.
    The user app polls this periodically instead of fetching all articles.
    The shared public cache prevents every connected reader from repeating the
    same Firestore queries.
    """
    def build() -> dict:
        # Latest article timestamp - sorted by updated_at and filtered in memory to prevent missing index errors
        latest_docs = query_to_list_with_timeout(
            db.collection("news_articles")
              .order_by("updated_at", direction=firestore.Query.DESCENDING)
              .limit(10)
        )
        latest_ts = None
        for doc in latest_docs:
            data = doc.to_dict() or {}
            if data.get("status") == ArticleStatus.PUBLISHED.value:
                ts = data.get("updated_at") or data.get("published_at")
                if ts:
                    latest_ts = ts.isoformat() if hasattr(ts, "isoformat") else str(ts)
                    break

        # Count breaking news — uses Firestore aggregation (costs ~1 read, not N reads)
        breaking_count = (
            db.collection("news_articles")
              .where(filter=firestore.FieldFilter("status", "==", ArticleStatus.PUBLISHED.value))
              .where(filter=firestore.FieldFilter("is_breaking", "==", True))
              .count()
              .get()[0][0].value
        )

        # Total article count — uses Firestore aggregation (costs ~1 read, not N reads)
        total_count = (
            db.collection("news_articles")
              .where(filter=firestore.FieldFilter("status", "==", ArticleStatus.PUBLISHED.value))
              .count()
              .get()[0][0].value
        )

        return {
            "latest_updated_at": latest_ts,
            "breaking_count": breaking_count,
            "total_articles": total_count,
        }

    return _with_public_cache(
        "news:live-status",
        "live_status",
        build,
        lambda: {
            "latest_updated_at": datetime.now(timezone.utc).isoformat(),
            "breaking_count": _fallback_breaking_page(1, 100, None).total,
            "total_articles": _fallback_published_page(1, 100, None).total,
        },
    )
