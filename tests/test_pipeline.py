"""
tests/test_pipeline.py
─────────────────────────────────────────────────────────────────────
End-to-end and unit tests for the news pipeline.

Run with:
    pytest tests/ -v
"""

import logging
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import app.models  # registers all ORM models on Base.metadata
from app.database import get_db
from app.main import app

# ─────────────────────────────────────────────────────────────────────
#  Test database (shared in-memory SQLite via StaticPool)
# ─────────────────────────────────────────────────────────────────────



# ─────────────────────────────────────────────────────────────────────
#  Health & Root
# ─────────────────────────────────────────────────────────────────────


def test_health(client: TestClient):
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] in ("ok", "degraded")
    assert "db_ok" in body


def test_live(client: TestClient):
    r = client.get("/live")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_root(client: TestClient):
    r = client.get("/")
    assert r.status_code == 200
    assert "admin" in r.json()
    assert "news" in r.json()
    assert "live" in r.json()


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


def test_homepage_uses_cache_when_database_later_fails(client: TestClient, db):
    first = client.get("/api/v1/news/homepage")
    assert first.status_code == 200

    def fail_collection(name):
        raise RuntimeError("database should not be called on fresh cache hit")

    db.collection = fail_collection
    second = client.get("/api/v1/news/homepage")
    assert second.status_code == 200
    assert second.json() == first.json()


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

    def test_tokenize(self):
        from app.services.dedup import tokenize
        tokens = tokenize("PM Modi visits Bengaluru to inaugurate new airport terminal!")
        assert "modi" in tokens
        assert "bengaluru" in tokens
        assert "inaugurate" in tokens
        assert "airport" in tokens
        assert "terminal" in tokens
        assert "to" not in tokens  # Stopword
        assert "pm" in tokens  # pm is length 2 and not a stopword

    def test_jaccard_similarity(self):
        from app.services.dedup import jaccard_similarity
        set1 = {"modi", "bengaluru", "airport"}
        set2 = {"modi", "airport", "inaugurate"}
        sim = jaccard_similarity(set1, set2)
        # Intersection = {"modi", "airport"} (2)
        # Union = {"modi", "bengaluru", "airport", "inaugurate"} (4)
        # Sim = 2/4 = 0.5
        assert sim == 0.5

    def test_check_semantic_duplicate(self, db):
        from app.services.dedup import check_semantic_duplicate
        from app.models import NewsArticle, ArticleStatus
        from datetime import datetime, timezone
        
        # Add a mock published article
        doc_ref = db.collection("news_articles").document()
        article = NewsArticle(
            id=doc_ref.id,
            source_id="source-1",
            url_hash="hash-1",
            original_url="https://source1.com/modi",
            raw_title="PM Modi visits Bengaluru to launch terminal",
            title_en="PM Modi visits Bengaluru to launch terminal",
            status=ArticleStatus.PUBLISHED.value,
            published_at=datetime.now(timezone.utc)
        )
        doc_ref.set(article.model_dump(exclude={"id"}))
        
        # This title has high overlap (modi, Bengaluru, launch, terminal)
        title_similar = "Narendra Modi inaugurates Bengaluru airport terminal today"
        is_dup, match = check_semantic_duplicate(db, title_similar, threshold=0.3)
        assert is_dup is True
        assert "PM Modi visits" in match
        
        # This title is completely different
        title_different = "Gold prices drop in Mumbai jewelry market"
        is_dup, match = check_semantic_duplicate(db, title_different)
        assert is_dup is False
        assert match is None

    def test_batch_check_seen_articles(self, db):
        from app.services.dedup import batch_check_seen_articles, url_hash
        from app.models import NewsArticle, ArticleStatus
        from datetime import datetime, timezone
        
        # Add a mock published article
        doc_ref = db.collection("news_articles").document()
        article = NewsArticle(
            id=doc_ref.id,
            source_id="source-1",
            url_hash=url_hash("https://source1.com/story-1"),
            dedup_key=url_hash("https://source1.com/story-1"),
            original_url="https://source1.com/story-1",
            raw_title="Some Story",
            status=ArticleStatus.PUBLISHED.value,
            published_at=datetime.now(timezone.utc)
        )
        doc_ref.set(article.model_dump(exclude={"id"}))
        
        # Test batch check
        raw_list = [
            {"source_id": "source-1", "original_url": "https://source1.com/story-1", "raw_title": "Some Story"},
            {"source_id": "source-1", "original_url": "https://source1.com/story-2", "raw_title": "New Story"}
        ]
        
        seen_set = batch_check_seen_articles(db, raw_list)
        assert url_hash("https://source1.com/story-1") in seen_set
        assert url_hash("https://source1.com/story-2") not in seen_set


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
            (
                "Kelce caught in fresh Blake Lively-Taylor Swift drama rumors",
                "Entertainment",
            ),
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


class TestProductionMaintenance:
    def test_duplicate_prevention_uses_source_title_when_url_missing(self, db):
        from app.models import ArticleStatus, NewsArticle, NewsSource
        from app.services.dedup import article_already_seen, article_dedup_key

        source = NewsSource(name="Dedup", domain="dedup.test", feed_url="http://dedup.test/rss")
        other_source = NewsSource(name="Other Dedup", domain="other-dedup.test", feed_url="http://other.test/rss")
        db.add_all([source, other_source])
        db.flush()

        raw = {"source_id": source.id, "original_url": "", "raw_title": "Same title"}
        key = article_dedup_key(raw)
        db.add(
            NewsArticle(
                source_id=source.id,
                url_hash=key,
                dedup_key=key,
                original_url="",
                raw_title="Same title",
                status=ArticleStatus.DRAFT,
            )
        )
        db.commit()

        assert article_already_seen(db, raw) is True
        assert article_already_seen(
            db,
            {"source_id": other_source.id, "original_url": "", "raw_title": "Same title"},
        ) is False

    def test_cleanup_job_deletes_old_records(self, db):
        from app.models import ArticleStatus, NewsArticle, NewsSource, PipelineRun, ReviewQueue
        from app.services.maintenance import cleanup_old_records

        old = datetime.now(timezone.utc) - timedelta(days=200)
        source = NewsSource(name="Cleanup", domain="cleanup.test", feed_url="http://cleanup.test/rss")
        db.add(source)
        db.flush()
        article = NewsArticle(
            source_id=source.id,
            url_hash="c" * 64,
            dedup_key="c" * 64,
            original_url="https://cleanup.test/old",
            raw_title="Old draft",
            status=ArticleStatus.DRAFT,
            created_at=old,
        )
        db.add(article)
        db.flush()
        db.add(ReviewQueue(article_id=article.id, created_at=old))
        db.add(PipelineRun(status="success", started_at=old))
        article_id = article.id
        db.commit()

        stats = cleanup_old_records(db)

        assert stats["pipeline_runs_deleted"] >= 1
        assert stats["review_queue_deleted"] >= 1
        assert stats["unpublished_articles_deleted"] >= 1
        assert db.get(NewsArticle, article_id) is None

    def test_database_health_endpoint(self, client):
        response = client.get("/api/v1/admin/database/health")

        assert response.status_code == 200
        body = response.json()
        assert body["database_status"] in ("ok", "degraded")
        assert "article_count" in body
        assert "queue_count" in body
        assert "last_pipeline_run" in body
        assert "database_size_estimate_bytes" in body

    def test_source_failure_tracking_logs_degraded_threshold(self, db, caplog):
        from app.models import NewsSource
        from app.services.monitoring import MAX_CONSECUTIVE_FAILURES, record_source_failure

        source = NewsSource(
            name="Warning Source",
            domain="warning-source.test",
            feed_url="http://warning-source.test/rss",
        )
        db.add(source)
        db.flush()

        caplog.set_level(logging.WARNING)
        for _ in range(MAX_CONSECUTIVE_FAILURES):
            record_source_failure(db, source, "RSS timeout")

        assert "SOURCE DEGRADED" in caplog.text


def test_prioritize_and_limit_articles_breaking_first(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app.config import settings
    from app.services.dedup import url_hash
    from app.services.pipeline import _prioritize_and_limit_articles

    now = datetime.now(timezone.utc)
    monkeypatch.setattr(settings, "max_articles_per_run", 3)

    raw_articles = [
        {
            "original_url": "https://example.com/seen",
            "raw_title": "BREAKING: Already seen story",
            "raw_content": "Urgent alert",
            "published_at": now,
        },
        {
            "original_url": "https://example.com/normal-new",
            "raw_title": "City opens new park",
            "raw_content": "Regular local update",
            "published_at": now,
        },
        {
            "original_url": "https://example.com/normal-old",
            "raw_title": "Yesterday market report",
            "raw_content": "Stocks closed steady",
            "published_at": now - timedelta(hours=3),
        },
        {
            "original_url": "https://example.com/breaking-1",
            "raw_title": "BREAKING: Major storm alert",
            "raw_content": "Urgent weather warning",
            "published_at": now - timedelta(hours=1),
        },
        {
            "original_url": "https://example.com/breaking-2",
            "raw_title": "Earthquake tremors felt in region",
            "raw_content": "Breaking alert issued",
            "published_at": now - timedelta(hours=2),
        },
    ]

    seen_set = {url_hash("https://example.com/seen")}
    stats = {"skipped_dedup": 0}

    selected = _prioritize_and_limit_articles(raw_articles, seen_set, stats)

    assert stats["skipped_dedup"] == 1
    assert stats["skipped_limit"] == 1
    assert [item["original_url"] for item in selected] == [
        "https://example.com/breaking-1",
        "https://example.com/breaking-2",
        "https://example.com/normal-new",
    ]
