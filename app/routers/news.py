"""
app/routers/news.py
─────────────────────────────────────────────────────────────────────
Public-facing news endpoints (the website-facing API).
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import ArticleStatus, NewsArticle
from app.schemas import NewsArticleDetail, NewsArticleSummary, PaginatedNews

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/news", tags=["News (Public)"])


def _to_summary(article: NewsArticle) -> NewsArticleSummary:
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
        source_name=article.source.name,
        source_domain=article.source.domain,
        source_url=article.original_url,
        original_url=article.original_url,
        published_at=article.published_at,
    )


# ─────────────────────────────────────────────────────────────────────
#  List & Search
# ─────────────────────────────────────────────────────────────────────


@router.get(
    "/",
    response_model=PaginatedNews,
    summary="List all published news articles",
)
def list_published(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> PaginatedNews:
    query = db.query(NewsArticle).filter(NewsArticle.status == ArticleStatus.PUBLISHED)
    total = query.count()
    items = (
        query.order_by(NewsArticle.published_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    return PaginatedNews(
        total=total,
        page=page,
        page_size=page_size,
        items=[_to_summary(a) for a in items],
    )


@router.get(
    "/homepage",
    summary="Curated homepage payload",
)
def get_homepage(db: Session = Depends(get_db)) -> dict:
    base_query = db.query(NewsArticle).filter(
        NewsArticle.status == ArticleStatus.PUBLISHED
    )

    breaking = (
        base_query.filter(NewsArticle.is_breaking.is_(True))
        .order_by(NewsArticle.published_at.desc())
        .limit(5)
        .all()
    )

    latest = (
        base_query.filter(NewsArticle.is_breaking.is_(False))
        .order_by(NewsArticle.published_at.desc())
        .limit(10)
        .all()
    )

    return {
        "breaking": [_to_summary(a) for a in breaking],
        "latest": [_to_summary(a) for a in latest],
    }


@router.get(
    "/breaking",
    response_model=PaginatedNews,
    summary="List breaking news",
)
def list_breaking(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> PaginatedNews:
    query = db.query(NewsArticle).filter(
        NewsArticle.status == ArticleStatus.PUBLISHED, NewsArticle.is_breaking.is_(True)
    )
    total = query.count()
    items = (
        query.order_by(NewsArticle.published_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    return PaginatedNews(
        total=total,
        page=page,
        page_size=page_size,
        items=[_to_summary(a) for a in items],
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
    db: Session = Depends(get_db),
) -> PaginatedNews:
    query = db.query(NewsArticle).filter(
        NewsArticle.status == ArticleStatus.PUBLISHED,
        NewsArticle.category == category.title(),
    )
    total = query.count()
    items = (
        query.order_by(NewsArticle.published_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    return PaginatedNews(
        total=total,
        page=page,
        page_size=page_size,
        items=[_to_summary(a) for a in items],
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
    db: Session = Depends(get_db),
) -> PaginatedNews:
    query = db.query(NewsArticle).filter(
        NewsArticle.status == ArticleStatus.PUBLISHED,
        or_(
            NewsArticle.title_en.ilike(f"%{q}%"),
            NewsArticle.raw_title.ilike(f"%{q}%"),
            NewsArticle.content_en.ilike(f"%{q}%"),
            NewsArticle.raw_content.ilike(f"%{q}%"),
            NewsArticle.summary.ilike(f"%{q}%"),
        ),
    )
    total = query.count()
    items = (
        query.order_by(NewsArticle.published_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    return PaginatedNews(
        total=total,
        page=page,
        page_size=page_size,
        items=[_to_summary(a) for a in items],
    )


# ─────────────────────────────────────────────────────────────────────
#  Single article
# ─────────────────────────────────────────────────────────────────────


@router.get(
    "/article/{slug}",
    response_model=NewsArticleDetail,
    summary="Get a single published article by slug",
)
def get_article_by_slug(
    slug: str,
    db: Session = Depends(get_db),
) -> NewsArticleDetail:
    article = (
        db.query(NewsArticle)
        .filter(NewsArticle.slug == slug, NewsArticle.status == ArticleStatus.PUBLISHED)
        .first()
    )
    if not article:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Article '{slug}' not found.",
        )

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
        source_name=article.source.name,
        source_domain=article.source.domain,
        source_url=article.original_url,
        original_url=article.original_url,
        published_at=article.published_at,
        meta_description=article.meta_description,
        og_title=article.og_title,
        og_description=article.og_description,
        canonical_url=article.canonical_url,
    )
