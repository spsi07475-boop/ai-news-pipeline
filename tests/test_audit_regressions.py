from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # registers ORM models on Base.metadata
from app.database import Base, get_db
from app.main import app
from app.models import ArticleStatus, NewsArticle, NewsSource, ReviewQueue, ReviewStatus


_engine = create_engine(
    "sqlite://",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=_engine)


def _override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(scope="module", autouse=True)
def setup_db():
    Base.metadata.create_all(bind=_engine)
    app.dependency_overrides[get_db] = _override_get_db
    yield
    Base.metadata.drop_all(bind=_engine)
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def clear_db():
    Base.metadata.drop_all(bind=_engine)
    Base.metadata.create_all(bind=_engine)


@pytest.fixture
def client():
    with TestClient(app, raise_server_exceptions=True) as c:
        yield c


@pytest.fixture
def db():
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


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
        route
        for route in app.routes
        if getattr(route, "path", None) == "/api/v1/admin/runs"
        and "GET" in getattr(route, "methods", set())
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
