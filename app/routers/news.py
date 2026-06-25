"""
app/routers/news.py
─────────────────────────────────────────────────────────────────────
Public-facing news endpoints (the website-facing API) using Firestore.
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, status
from google.api_core.exceptions import GoogleAPICallError
from google.cloud import firestore
from app.database import get_db
from app.models import ArticleStatus, NewsArticle, NewsSource
from app.schemas import NewsArticleDetail, NewsArticleSummary, PaginatedNews
from app.services.firestore_utils import model_from_doc

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/news", tags=["News (Public)"])


def _empty_page(page: int, page_size: int) -> PaginatedNews:
    return PaginatedNews(total=0, page=page, page_size=page_size, items=[])


def _log_firestore_unavailable(endpoint: str, exc: Exception) -> None:
    logger.warning("Firestore unavailable for %s: %s", endpoint, exc)


def _get_sources_map(db: firestore.Client) -> dict[str, NewsSource]:
    sources = {}
    docs = db.collection("news_sources").stream()
    for doc in docs:
        sources[doc.id] = model_from_doc(NewsSource, doc)
    return sources


def _source_published_at(article: NewsArticle):
    return article.original_published_at or article.published_at or article.created_at


def _uploaded_at(article: NewsArticle):
    return article.published_at or article.created_at


def _sort_key(article: NewsArticle):
    display_time = _source_published_at(article)
    timestamp = display_time.timestamp() if display_time else 0
    return (getattr(article, "priority", 4), -timestamp)


def _to_summary(article: NewsArticle, source: NewsSource | None) -> NewsArticleSummary:
    original_published_at = article.original_published_at
    source_published_at = _source_published_at(article)
    uploaded_at = _uploaded_at(article)

    return NewsArticleSummary(
        id=article.id,
        slug=article.slug,
        title=article.title_en or article.raw_title,
        summary=article.summary,
        category=article.category,
        tags=article.tags,
        image_url=article.image_url,
        author=article.author,
        is_breaking=article.is_breaking,
        source_name=source.name if source else "Unknown",
        source_domain=source.domain if source else "unknown",
        source_url=article.original_url,
        original_url=article.original_url,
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
    db: firestore.Client = Depends(get_db),
) -> PaginatedNews:
    try:
        query = db.collection("news_articles").where(filter=firestore.FieldFilter("status", "==", ArticleStatus.PUBLISHED.value)).order_by("published_at", direction=firestore.Query.DESCENDING)
        
        docs = list(query.stream())
        all_items = [model_from_doc(NewsArticle, doc) for doc in docs]
        all_items.sort(key=_sort_key)
        
        total = len(all_items)
        start = (page - 1) * page_size
        end = start + page_size
        items = all_items[start:end]
        
        sources = _get_sources_map(db)

        return PaginatedNews(
            total=total,
            page=page,
            page_size=page_size,
            items=[_to_summary(a, sources.get(a.source_id)) for a in items],
        )
    except GoogleAPICallError as exc:
        _log_firestore_unavailable("list_published", exc)
        return _empty_page(page, page_size)


@router.get(
    "/homepage",
    summary="Curated homepage payload",
)
def get_homepage(db: firestore.Client = Depends(get_db)) -> dict:
    try:
        sources = _get_sources_map(db)
        
        breaking_docs = db.collection("news_articles").where(filter=firestore.FieldFilter("status", "==", ArticleStatus.PUBLISHED.value)).where(filter=firestore.FieldFilter("is_breaking", "==", True)).order_by("published_at", direction=firestore.Query.DESCENDING).limit(20).stream()
        breaking = [model_from_doc(NewsArticle, doc) for doc in breaking_docs]
        breaking.sort(key=_sort_key)
        breaking = breaking[:25]
        
        latest_docs = db.collection("news_articles").where(filter=firestore.FieldFilter("status", "==", ArticleStatus.PUBLISHED.value)).where(filter=firestore.FieldFilter("is_breaking", "==", False)).order_by("published_at", direction=firestore.Query.DESCENDING).limit(50).stream()
        latest = [model_from_doc(NewsArticle, doc) for doc in latest_docs]
        latest.sort(key=_sort_key)
        latest = latest[:40]

        return {
            "breaking": [_to_summary(a, sources.get(a.source_id)) for a in breaking],
            "latest": [_to_summary(a, sources.get(a.source_id)) for a in latest],
        }
    except GoogleAPICallError as exc:
        _log_firestore_unavailable("get_homepage", exc)
        return {"breaking": [], "latest": [], "warning": "News database is temporarily unavailable."}


@router.get(
    "/breaking",
    response_model=PaginatedNews,
    summary="List breaking news",
)
def list_breaking(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: firestore.Client = Depends(get_db),
) -> PaginatedNews:
    try:
        query = db.collection("news_articles").where(filter=firestore.FieldFilter("status", "==", ArticleStatus.PUBLISHED.value)).where(filter=firestore.FieldFilter("is_breaking", "==", True)).order_by("published_at", direction=firestore.Query.DESCENDING)
        
        docs = list(query.stream())
        all_items = [model_from_doc(NewsArticle, doc) for doc in docs]
        all_items.sort(key=_sort_key)
        
        total = len(all_items)
        start = (page - 1) * page_size
        end = start + page_size
        items = all_items[start:end]
        
        sources = _get_sources_map(db)

        return PaginatedNews(
            total=total,
            page=page,
            page_size=page_size,
            items=[_to_summary(a, sources.get(a.source_id)) for a in items],
        )
    except GoogleAPICallError as exc:
        _log_firestore_unavailable("list_breaking", exc)
        return _empty_page(page, page_size)


@router.get(
    "/category/{category}",
    response_model=PaginatedNews,
    summary="List news by category",
)
def list_category(
    category: str,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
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
    
    try:
        target_category = cat_mapping.get(cat_param) or category.title()
        query = db.collection("news_articles").where(filter=firestore.FieldFilter("status", "==", ArticleStatus.PUBLISHED.value)).where(filter=firestore.FieldFilter("category", "==", target_category)).order_by("published_at", direction=firestore.Query.DESCENDING)
        
        docs = list(query.stream())
        all_items = [model_from_doc(NewsArticle, doc) for doc in docs]
        all_items.sort(key=_sort_key)
        
        total = len(all_items)
        start = (page - 1) * page_size
        end = start + page_size
        items = all_items[start:end]
        
        sources = _get_sources_map(db)

        return PaginatedNews(
            total=total,
            page=page,
            page_size=page_size,
            items=[_to_summary(a, sources.get(a.source_id)) for a in items],
        )
    except GoogleAPICallError as exc:
        _log_firestore_unavailable("list_category", exc)
        return _empty_page(page, page_size)


@router.get(
    "/search",
    response_model=PaginatedNews,
    summary="Search news articles",
)
def search_news(
    q: str = Query(..., min_length=2),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: firestore.Client = Depends(get_db),
) -> PaginatedNews:
    try:
        # Firestore doesn't support full-text search out of the box, filtering in memory for demo
        docs = list(db.collection("news_articles").where(filter=firestore.FieldFilter("status", "==", ArticleStatus.PUBLISHED.value)).stream())
        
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
                matched_items.append(model_from_doc(NewsArticle, doc))
                
        matched_items.sort(key=_sort_key)
        
        total = len(matched_items)
        start = (page - 1) * page_size
        end = start + page_size
        items = matched_items[start:end]
        
        sources = _get_sources_map(db)

        return PaginatedNews(
            total=total,
            page=page,
            page_size=page_size,
            items=[_to_summary(a, sources.get(a.source_id)) for a in items],
        )
    except GoogleAPICallError as exc:
        _log_firestore_unavailable("search_news", exc)
        return _empty_page(page, page_size)


@router.get(
    "/article/{slug}",
    response_model=NewsArticleDetail,
    summary="Get a single published article by slug",
)
def get_article_by_slug(
    slug: str,
    db: firestore.Client = Depends(get_db),
) -> NewsArticleDetail:
    try:
        docs = list(db.collection("news_articles").where(filter=firestore.FieldFilter("slug", "==", slug)).where(filter=firestore.FieldFilter("status", "==", ArticleStatus.PUBLISHED.value)).limit(1).stream())
    except GoogleAPICallError as exc:
        _log_firestore_unavailable("get_article_by_slug", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="News database is temporarily unavailable.",
        )
    
    if not docs:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Article '{slug}' not found.",
        )
        
    article = model_from_doc(NewsArticle, docs[0])
    sources = _get_sources_map(db)
    source = sources.get(article.source_id)
    original_published_at = article.original_published_at
    source_published_at = _source_published_at(article)
    uploaded_at = _uploaded_at(article)

    return NewsArticleDetail(
        id=article.id,
        slug=article.slug,
        title=article.title_en or article.raw_title,
        content=article.content_en,
        summary=article.summary,
        category=article.category,
        tags=article.tags,
        image_url=article.image_url,
        author=article.author,
        is_breaking=article.is_breaking,
        source_name=source.name if source else "Unknown",
        source_domain=source.domain if source else "unknown",
        source_url=article.original_url,
        original_url=article.original_url,
        original_published_at=original_published_at,
        published_at=source_published_at,
        uploaded_at=uploaded_at,
        meta_description=article.meta_description,
        og_title=article.og_title,
        og_description=article.og_description,
        canonical_url=article.canonical_url,
    )
