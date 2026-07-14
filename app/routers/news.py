"""
app/routers/news.py
─────────────────────────────────────────────────────────────────────
Public-facing news endpoints (the website-facing API) using Firestore.
"""

import logging
from datetime import datetime
from time import time
from zoneinfo import ZoneInfo
from collections.abc import Callable
from concurrent.futures import TimeoutError as QueryTimeoutError

from fastapi import APIRouter, Depends, HTTPException, Query, status
from google.api_core.exceptions import GoogleAPICallError
from google.cloud import firestore
from app.database import get_db, query_to_list_with_timeout
from app.models import ArticleStatus, NewsArticle, NewsSource
from app.schemas import NewsArticleDetail, NewsArticleSummary, PaginatedNews
from app.services.firestore_utils import model_from_doc
from app.services.public_cache import get_public_cache, set_public_cache
from app.services.maintenance import article_news_datetime, live_news_cutoff
from app.config import settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/news", tags=["News (Public)"])
_sources_cache: tuple[float, dict[str, NewsSource]] | None = None


def _empty_page(page: int, page_size: int) -> PaginatedNews:
    return PaginatedNews(total=0, page=page, page_size=page_size, items=[])


def _log_firestore_unavailable(endpoint: str, exc: Exception) -> None:
    logger.warning("Firestore unavailable for %s: %s", endpoint, exc)


def _daily_public_cache_key(key: str) -> str:
    local_date = datetime.now(ZoneInfo(settings.news_timezone)).date().isoformat()
    return f"{local_date}:{key}"


def _with_public_cache(key: str, endpoint: str, build: Callable[[], object], fallback: Callable[[], object]) -> object:
    scoped_key = _daily_public_cache_key(key)
    cached = get_public_cache(scoped_key)
    if cached is not None:
        return cached

    try:
        return set_public_cache(scoped_key, build())
    except (GoogleAPICallError, QueryTimeoutError, TimeoutError) as exc:
        _log_firestore_unavailable(endpoint, exc)
        stale = get_public_cache(scoped_key, allow_stale=True)
        if stale is None:
            stale = get_public_cache(key, allow_stale=True)
        if stale is not None:
            if isinstance(stale, dict):
                stale["warning"] = "Showing cached news because the database is temporarily unavailable."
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


def _sort_key(article: NewsArticle, preferred_language: str | None = None):
    latest_time = _uploaded_at(article) or _source_published_at(article)
    timestamp = latest_time.timestamp() if latest_time else 0
    lang_priority = 0
    if preferred_language and _language(article) != preferred_language:
        lang_priority = 1
    return (lang_priority, getattr(article, "priority", 4), -timestamp)


def _language(article: NewsArticle) -> str:
    return "kn" if str(article.original_language).lower().startswith("kn") else "en"


def _matches_language(article: NewsArticle, language: str | None) -> bool:
    if language == "en":
        return article.title_en is not None
    return True


def _is_live_article(article: NewsArticle) -> bool:
    return (article_news_datetime(article.model_dump()) or article.created_at) >= live_news_cutoff()


def _visible_articles(docs, language: str | None) -> list[NewsArticle]:
    items = [model_from_doc(NewsArticle, doc) for doc in docs]
    matched = [item for item in items if _matches_language(item, language)]
    
    live_matched = [item for item in matched if _is_live_article(item)]
    if len(live_matched) < 10:
        return matched
    return live_matched


def _display_summary(article: NewsArticle, preferred_language: str | None = None) -> str | None:
    if preferred_language == "kn" and _language(article) == "kn":
        text = (article.raw_content or "").strip()
        return f"{text[:240].rstrip()}…" if len(text) > 240 else text
    return article.summary


def _to_summary(article: NewsArticle, source: NewsSource | None, preferred_language: str | None = None) -> NewsArticleSummary:
    original_published_at = article.original_published_at
    source_published_at = _source_published_at(article)
    uploaded_at = _uploaded_at(article)

    show_kn = (preferred_language == "kn" and _language(article) == "kn")
    title = (article.raw_title if show_kn else (article.title_en or article.raw_title)) or "Untitled"
    summary = _display_summary(article, preferred_language) or ""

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
        source_name=source.name if source else "Unknown",
        source_domain=source.domain if source else "unknown",
        source_url=article.original_url or "",
        original_url=article.original_url or "",
        original_published_at=original_published_at,
        published_at=source_published_at,
        uploaded_at=uploaded_at,
    )


@router.get(
    "/",
    response_model=PaginatedNews,
    summary="List all published news articles",
)
def list_published(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    language: str | None = Query(default=None, pattern="^(en|kn)$"),
    db: firestore.Client = Depends(get_db),
) -> PaginatedNews:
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
        lambda: _empty_page(page, page_size),
    )


@router.get(
    "/homepage",
    summary="Curated homepage payload",
)
def get_homepage(
    language: str | None = Query(default=None, pattern="^(en|kn)$"),
    db: firestore.Client = Depends(get_db),
) -> dict:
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
        lambda: {"breaking": [], "latest": [], "warning": "News database is temporarily unavailable."},
    )


@router.get(
    "/breaking",
    response_model=PaginatedNews,
    summary="List breaking news",
)
def list_breaking(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    language: str | None = Query(default=None, pattern="^(en|kn)$"),
    db: firestore.Client = Depends(get_db),
) -> PaginatedNews:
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
        lambda: _empty_page(page, page_size),
    )


@router.get(
    "/category/{category}",
    response_model=PaginatedNews,
    summary="List news by category",
)
def list_category(
    category: str,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    language: str | None = Query(default=None, pattern="^(en|kn)$"),
    db: firestore.Client = Depends(get_db),
) -> PaginatedNews:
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
    
    def build() -> PaginatedNews:
        target_category = cat_mapping.get(cat_param) or category.title()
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
        lambda: _empty_page(page, page_size),
    )


@router.get(
    "/search",
    response_model=PaginatedNews,
    summary="Search news articles",
)
def search_news(
    q: str = Query(..., min_length=2),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    language: str | None = Query(default=None, pattern="^(en|kn)$"),
    db: firestore.Client = Depends(get_db),
) -> PaginatedNews:
    def build() -> PaginatedNews:
        # Firestore doesn't support full-text search out of the box, filtering in memory for demo
        docs = query_to_list_with_timeout(db.collection("news_articles").where(filter=firestore.FieldFilter("status", "==", ArticleStatus.PUBLISHED.value)).order_by("published_at", direction=firestore.Query.DESCENDING).limit(settings.public_news_query_limit))
        
        q_lower = q.lower()
        matched_items = []
        for doc in docs:
            data = doc.to_dict() or {}
            if (
                q_lower in str(data.get("title_en", "")).lower() or
                q_lower in str(data.get("raw_title", "")).lower() or
                q_lower in str(data.get("content_en", "")).lower() or
                q_lower in str(data.get("raw_content", "")).lower() or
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
        lambda: _empty_page(page, page_size),
    )


@router.get(
    "/article/{slug}",
    response_model=NewsArticleDetail,
    summary="Get a single published article by slug",
)
def get_article_by_slug(
    slug: str,
    language: str | None = Query(default=None, pattern="^(en|kn)$"),
    db: firestore.Client = Depends(get_db),
) -> NewsArticleDetail:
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
        source = sources.get(article.source_id)
        original_published_at = article.original_published_at
        source_published_at = _source_published_at(article)
        uploaded_at = _uploaded_at(article)

        show_kn = (language == "kn" and _language(article) == "kn")
        title = (article.raw_title if show_kn else (article.title_en or article.raw_title)) or "Untitled"
        content = (article.raw_content if show_kn else (article.content_en or article.raw_content)) or ""
        summary = _display_summary(article, language) or ""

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
            source_name=source.name if source else "Unknown",
            source_domain=source.domain if source else "unknown",
            source_url=article.original_url or "",
            original_url=article.original_url or "",
            original_published_at=original_published_at,
            published_at=source_published_at,
            uploaded_at=uploaded_at,
            meta_description=article.meta_description,
            og_title=article.og_title,
            og_description=article.og_description,
            canonical_url=article.canonical_url,
        )

    result = _with_public_cache(
        f"news:article:{slug}:{language or 'all'}",
        "get_article_by_slug",
        build,
        lambda: None,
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
def get_live_status(db: firestore.Client = Depends(get_db)) -> dict:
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
        lambda: {"latest_updated_at": None, "breaking_count": 0, "total_articles": 0},
    )
