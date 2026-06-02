"""
tests/test_pipeline.py
─────────────────────────────────────────────────────────────────────
End-to-end and unit tests for the news pipeline.

Run with:
    pytest tests/ -v
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # registers all ORM models on Base.metadata
from app.database import Base, get_db
from app.main import app

# ─────────────────────────────────────────────────────────────────────
#  Test database (shared in-memory SQLite via StaticPool)
# ─────────────────────────────────────────────────────────────────────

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


@pytest.fixture(scope="module")
def client():
    Base.metadata.create_all(bind=_engine)
    app.dependency_overrides[get_db] = _override_get_db
    with TestClient(app, raise_server_exceptions=True) as c:
        yield c
    Base.metadata.drop_all(bind=_engine)
    app.dependency_overrides.clear()


@pytest.fixture
def db():
    """Provide a DB session for direct service-layer tests."""
    Base.metadata.create_all(bind=_engine)
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()


# ─────────────────────────────────────────────────────────────────────
#  Health & Root
# ─────────────────────────────────────────────────────────────────────


def test_health(client: TestClient):
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] in ("ok", "degraded")
    assert "db_ok" in body


def test_root(client: TestClient):
    r = client.get("/")
    assert r.status_code == 200
    assert "admin" in r.json()
    assert "news" in r.json()


# ─────────────────────────────────────────────────────────────────────
#  News endpoints (empty DB)
# ─────────────────────────────────────────────────────────────────────


def test_list_news_empty(client: TestClient):
    r = client.get("/api/v1/news/")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 0
    assert body["items"] == []


def test_get_homepage(client: TestClient):
    r = client.get("/api/v1/news/homepage")
    assert r.status_code == 200
    assert "breaking" in r.json()
    assert "latest" in r.json()


def test_get_article_not_found(client: TestClient):
    r = client.get("/api/v1/news/article/non-existent-slug")
    assert r.status_code == 404


# ─────────────────────────────────────────────────────────────────────
#  Admin endpoints
# ─────────────────────────────────────────────────────────────────────


def test_list_runs_empty(client: TestClient):
    r = client.get("/api/v1/admin/runs")
    assert r.status_code == 200
    assert isinstance(r.json(), list)


def test_review_queue_empty(client: TestClient):
    r = client.get("/api/v1/admin/queue")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 0


# ─────────────────────────────────────────────────────────────────────
#  Service unit tests
# ─────────────────────────────────────────────────────────────────────


class TestDedup:
    def test_url_hash_deterministic(self):
        from app.services.dedup import url_hash

        h1 = url_hash("https://bbc.com/news/story-123")
        h2 = url_hash("https://bbc.com/news/story-123")
        assert h1 == h2
        assert len(h1) == 64

    def test_content_fingerprint_deterministic(self):
        from app.services.dedup import content_fingerprint

        fp = content_fingerprint("Hello world this is a test article.")
        assert len(fp) == 64


class TestCleaner:
    def test_strip_html(self):
        from app.services.cleaner import strip_html

        assert strip_html("<p>Hello <b>world</b></p>") == "\nHello world"

    def test_clean_article_dict(self):
        from app.services.cleaner import clean_article

        raw = {
            "raw_title": "<b>Big News</b>",
            "raw_content": "<p>Story content here.</p>",
        }
        cleaned = clean_article(raw)
        assert "<b>" not in cleaned["clean_title"]
        assert "<p>" not in cleaned["clean_content"]
        assert "Big News" in cleaned["clean_title"]


class TestCategorizer:
    def test_technology_category(self):
        from app.services.categorizer import categorize_article

        res = categorize_article(
            {
                "title_en": "New AI algorithm from Google",
                "summary": "machine learning deep learning",
            }
        )
        assert res["category"] == "Technology"
        assert len(res["tags"]) > 0

    def test_other_fallback(self):
        from app.services.categorizer import categorize_article

        res = categorize_article({"title_en": "aaa bbb ccc", "summary": "zzz qqq mmm"})
        assert res["category"] == "General"

    @pytest.mark.parametrize(
        ("headline", "expected_category"),
        [
            ("Five new Supreme Court judges sworn in", "Politics"),
            ("Microsoft tells engineers to stop using Anthropic's Claude", "Technology"),
            ("Ebola outbreak: India sends aid to Africa CDC", "Health"),
            ("Rajat Patidar's first words after RCB title win", "Sports"),
            ("Shahid Kapoor-Kriti Sanon chemistry wins hearts", "Entertainment"),
            ("NSUI moves Delhi HC over CBSE marking system", "Education"),
        ],
    )
    def test_requested_headline_categories(self, headline, expected_category):
        from app.services.categorizer import categorize_article

        res = categorize_article({"title_en": headline, "summary": ""})

        assert res["category"] == expected_category

    @pytest.mark.parametrize(
        ("headline", "expected_category"),
        [
            ("West Bengal BJP shuts doors on TMC rebels", "Politics"),
            ("Youth Congress to intensify nationwide protests", "Politics"),
            ("Google plans to release Wolbachia-infected mosquitoes", "Health"),
            ("Monsoon likely to set in over Kerala", "World"),
        ],
    )
    def test_regression_headlines_do_not_default_to_technology(
        self, headline, expected_category
    ):
        from app.services.categorizer import categorize_article

        res = categorize_article({"title_en": headline, "summary": ""})

        assert res["category"] == expected_category


class TestSummarizer:
    def test_quality_score(self):
        from app.services.summarizer import calculate_quality_score

        score = calculate_quality_score(
            "A long content piece " * 25, "Summary of the piece " * 5, "Good Title"
        )
        assert score > 40.0


class TestPublisher:
    """Test approve/reject logic with ORM objects."""

    def test_approve_generates_seo(self, db):
        from app.models import (
            ArticleStatus,
            NewsArticle,
            NewsSource,
            ReviewQueue,
            ReviewStatus,
        )
        from app.services.publisher import approve_item

        source = NewsSource(name="Test", domain="test.com", feed_url="http://test.com")
        db.add(source)
        db.flush()

        article = NewsArticle(
            source_id=source.id,
            url_hash="a" * 64,
            original_url="https://test.com/approve-test",
            raw_title="Test Title Here",
            title_en="Test Title Here",
            summary="A short summary",
            status=ArticleStatus.PENDING_REVIEW,
        )
        db.add(article)
        db.flush()

        queue_item = ReviewQueue(article_id=article.id, status=ReviewStatus.PENDING)
        db.add(queue_item)
        db.flush()

        published = approve_item(db, queue_item, is_breaking=True)
        assert published.status == ArticleStatus.PUBLISHED
        assert published.slug.startswith("test-title-here-")
        assert published.meta_description == "A short summary"
        assert published.is_breaking is True
        assert queue_item.status == ReviewStatus.APPROVED

        db.rollback()
