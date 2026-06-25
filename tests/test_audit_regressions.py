from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

import app.models  # registers ORM models on Base.metadata
from app.database import get_db
from app.main import app
from app.models import ArticleStatus, NewsArticle, NewsSource, ReviewQueue, ReviewStatus


def _registered_http_routes(route, prefix=""):
    route_path = getattr(route, "path", None)
    methods = getattr(route, "methods", None)
    if route_path is not None and methods is not None:
        yield prefix + route_path, methods

    include_context = getattr(route, "include_context", None)
    included_router = getattr(include_context, "included_router", None)
    if included_router is None:
        return

    nested_prefix = prefix + getattr(include_context, "prefix", "")
    for nested_route in getattr(included_router, "routes", []):
        yield from _registered_http_routes(nested_route, nested_prefix)


def _source(db, domain="audit.test"):
    source = NewsSource(name="Audit Source", domain=domain, feed_url="https://audit.test/rss")
    db.add(source)
    db.flush()
    return source


def _pending_article(db, source, title="Pending Audit", is_breaking=False):
    article = NewsArticle(
        source_id=source.id,
        url_hash=f"{title.lower().replace(' ', '-')}-hash",
        original_url=f"https://{source.domain}/{title.lower().replace(' ', '-')}",
        raw_title=title,
        title_en=title,
        content_en="Audit content",
        summary="Audit summary",
        category="General",
        status=ArticleStatus.PENDING_REVIEW,
        is_breaking=is_breaking,
    )
    db.add(article)
    db.flush()
    item = ReviewQueue(article_id=article.id, status=ReviewStatus.PENDING)
    db.add(item)
    db.flush()
    return article, item


def test_no_duplicate_admin_runs_route_registered():
    matches = [
        path
        for route in app.routes
        for path, methods in _registered_http_routes(route)
        if path == "/api/v1/admin/runs" and "GET" in methods
    ]
    assert len(matches) == 1


def test_bulk_approve_uses_article_ids_not_queue_ids(client, db):
    source = _source(db)
    db.add(
        NewsArticle(
            source_id=source.id,
            url_hash="unqueued-article-hash",
            original_url="https://audit.test/unqueued",
            raw_title="Unqueued Article",
            status=ArticleStatus.DRAFT,
        )
    )
    db.flush()
    article, item = _pending_article(db, source, "Bulk Approval Target")
    assert article.id != item.id
    db.commit()

    response = client.post(
        "/api/v1/admin/queue/bulk-approve",
        json={"article_ids": [article.id], "notes": "bulk ok"},
    )

    assert response.status_code == 200
    assert response.json()["message"] == "1 items approved and published."
    db.refresh(article)
    db.refresh(item)
    assert article.status == ArticleStatus.PUBLISHED
    assert item.status == ReviewStatus.APPROVED


def test_approve_without_is_breaking_preserves_existing_flag(client, db):
    source = _source(db)
    article, item = _pending_article(
        db, source, title="Already Breaking", is_breaking=True
    )
    db.commit()

    response = client.post(f"/api/v1/admin/queue/{item.id}/approve", json={})

    assert response.status_code == 200
    db.refresh(article)
    assert article.is_breaking is True


def test_reapproving_reviewed_item_returns_conflict(client, db):
    source = _source(db)
    article, item = _pending_article(db, source, title="Approve Once")
    db.commit()

    assert client.post(f"/api/v1/admin/queue/{item.id}/approve", json={}).status_code == 200
    second = client.post(f"/api/v1/admin/queue/{item.id}/approve", json={})

    assert second.status_code == 409
    db.refresh(article)
    assert article.status == ArticleStatus.PUBLISHED


def test_search_matches_raw_title_when_title_en_missing(client, db):
    source = _source(db)
    article = NewsArticle(
        source_id=source.id,
        url_hash="raw-title-search-hash",
        original_url="https://audit.test/raw-title-search",
        raw_title="Fallback Meteor Story",
        raw_content="Raw body only",
        title_en=None,
        content_en=None,
        summary="Visible summary",
        category="Science",
        status=ArticleStatus.PUBLISHED,
        slug="fallback-meteor-story",
        published_at=datetime.now(timezone.utc),
    )
    db.add(article)
    db.commit()

    response = client.get("/api/v1/news/search?q=Meteor")

    assert response.status_code == 200
    titles = [item["title"] for item in response.json()["items"]]
    assert "Fallback Meteor Story" in titles


def test_public_news_handles_legacy_firestore_article_shapes(client, db):
    source = _source(db)
    db.collection("news_articles").document("legacy-article").set(
        {
            "source_id": 1,
            "url_hash": "legacy-shape-hash",
            "original_url": "https://audit.test/legacy-shape",
            "raw_title": "Legacy Shape Story",
            "title_en": "Legacy Shape Story",
            "summary": "Legacy summary",
            "category": "Technology",
            "tags": '["ai", "legacy"]',
            "status": ArticleStatus.PUBLISHED.value,
            "slug": "legacy-shape-story",
            "published_at": datetime.now(timezone.utc),
            "is_breaking": False,
        }
    )

    list_response = client.get("/api/v1/news/")
    search_response = client.get("/api/v1/news/search?q=Legacy")

    assert list_response.status_code == 200
    assert search_response.status_code == 200
    items = {item["slug"]: item for item in list_response.json()["items"]}
    assert items["legacy-shape-story"]["tags"] == ["ai", "legacy"]
    assert any(
        item["slug"] == "legacy-shape-story"
        for item in search_response.json()["items"]
    )


def test_failed_articles_do_not_block_content_dedup(db):
    from app.services.dedup import content_already_seen, content_fingerprint

    source = _source(db)
    fingerprint = content_fingerprint("This content failed before but can retry.")
    db.add(
        NewsArticle(
            source_id=source.id,
            url_hash="failed-fingerprint-hash",
            original_url="https://audit.test/failed-fingerprint",
            raw_title="Failed Fingerprint",
            content_fingerprint=fingerprint,
            status=ArticleStatus.FAILED,
        )
    )
    db.flush()

    assert content_already_seen(db, fingerprint) is False
