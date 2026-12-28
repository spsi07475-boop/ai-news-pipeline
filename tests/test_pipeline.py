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


class TestM1QuotaAndReliabilityFixes:
    def test_batch_check_uses_seen_articles_and_skips_news_articles_when_backfilled(self, db):
        from app.services.dedup import (
            batch_check_seen_articles,
            clear_seen_keys_cache,
            record_seen_article,
            url_hash,
        )

        seen_url = "https://example.com/seen-via-direct"
        unseen_url = "https://example.com/unseen-via-direct"
        seen_key = url_hash(seen_url)

        record_seen_article(db, seen_key, seen_key, "art-seen-1")
        db.collection("system_state").document("seen_articles_backfill").set(
            {"completed": True}
        )
        clear_seen_keys_cache()

        queried_collections = []
        original_collection = db.collection

        def tracked_collection(name):
            queried_collections.append(name)
            return original_collection(name)

        db.collection = tracked_collection
        seen_set = batch_check_seen_articles(
            db,
            [
                {"source_id": "s1", "original_url": seen_url, "raw_title": "Seen"},
                {"source_id": "s1", "original_url": unseen_url, "raw_title": "Unseen"},
            ],
        )

        assert seen_key in seen_set
        assert url_hash(unseen_url) not in seen_set
        assert "news_articles" not in queried_collections

    def test_batch_check_lazy_backfills_legacy_article_when_marker_missing(self, db):
        from app.models import ArticleStatus, NewsArticle
        from app.services.dedup import batch_check_seen_articles, url_hash

        legacy_url = "https://example.com/legacy-unbackfilled"
        key = url_hash(legacy_url)
        db.collection("news_articles").document("legacy-1").set(
            NewsArticle(
                id="legacy-1",
                source_id="s1",
                url_hash=key,
                dedup_key=key,
                original_url=legacy_url,
                raw_title="Legacy",
                status=ArticleStatus.PUBLISHED.value,
            ).model_dump(exclude={"id"})
        )

        seen_set = batch_check_seen_articles(
            db, [{"source_id": "s1", "original_url": legacy_url, "raw_title": "Legacy"}]
        )
        assert key in seen_set
        assert db.collection("seen_articles").document(key).get().exists is True

    def test_url_and_article_already_seen_check_seen_articles_first(self, db):
        from app.services.dedup import (
            article_already_seen,
            record_seen_article,
            url_already_seen,
            url_hash,
        )

        url = "https://example.com/direct-point-lookup"
        key = url_hash(url)
        record_seen_article(db, key, key, "art-direct")
        db.collection("system_state").document("seen_articles_backfill").set(
            {"completed": True}
        )

        assert url_already_seen(db, url) is True
        assert article_already_seen(db, {"source_id": "s1", "original_url": url}) is True
        assert url_already_seen(db, "https://example.com/never-seen") is False

    def test_content_already_seen_uses_recent_articles_and_content_fingerprints(self, db):
        from app.models import ArticleStatus
        from app.services.dedup import (
            content_already_seen,
            content_fingerprint,
            record_content_fingerprint,
        )

        fp_recent = content_fingerprint("Story already in recent published memory")
        recent = [
            {
                "id": "pub-1",
                "content_fingerprint": fp_recent,
                "status": ArticleStatus.PUBLISHED.value,
            }
        ]
        assert content_already_seen(db, fp_recent, exclude_article_id="new-1", recent_articles=recent) is True
        assert content_already_seen(db, fp_recent, exclude_article_id="pub-1", recent_articles=recent) is False

        fp_active = content_fingerprint("Story stored in content_fingerprints active")
        record_content_fingerprint(db, fp_active, "art-active", ArticleStatus.PUBLISHED.value)
        assert content_already_seen(db, fp_active, exclude_article_id="art-other") is True
        assert content_already_seen(db, fp_active, exclude_article_id="art-active") is False

        fp_failed = content_fingerprint("Story stored in content_fingerprints failed")
        record_content_fingerprint(db, fp_failed, "art-failed", ArticleStatus.FAILED.value)
        assert content_already_seen(db, fp_failed) is False

    def test_run_pipeline_skips_recent_published_when_no_selected_articles(self, db, monkeypatch):
        from app.services import collector, pipeline

        monkeypatch.setattr(collector, "collect_all_articles", lambda _db: ([], {}))
        monkeypatch.setattr(pipeline, "collect_all_articles", lambda _db: ([], {}))

        queried = []
        original_collection = db.collection

        def tracked_collection(name):
            queried.append(name)
            return original_collection(name)

        db.collection = tracked_collection
        run = pipeline.run_pipeline(db)

        assert run.status == "success"
        assert "news_articles" not in queried

    def test_pipeline_writes_content_fingerprint_after_check_and_clears_on_failure(self, db, monkeypatch):
        from app.models import ArticleStatus
        from app.services import pipeline
        from app.services.dedup import content_fingerprint

        monkeypatch.setattr(pipeline, "find_fallback_image", lambda title: None)
        monkeypatch.setattr(
            pipeline,
            "process_ai_enrichment",
            lambda d: {**d, "summary": "Short clean summary of the test article.", "quality_score": 80.0},
        )

        body = "Unique clean body text for content fingerprint lifecycle test."
        fp = content_fingerprint(body)
        recent_published = []

        stats1 = {}
        pipeline._process_article(
            db,
            {
                "source_id": "src-1",
                "original_url": "https://example.com/fp-1",
                "raw_title": "First Headline About City Transit",
                "raw_content": body,
                "raw_language": "en",
            },
            stats1,
            seen_set=set(),
            recent_published=recent_published,
        )
        assert stats1.get("auto_published") == 1
        fp_doc = db.collection("content_fingerprints").document(fp).get().to_dict()
        assert fp_doc["status"] == ArticleStatus.PUBLISHED.value
        first_article_id = fp_doc["article_id"]
        assert any(item.get("id") == first_article_id for item in recent_published)

        # Duplicate content from another URL must NOT overwrite existing active fingerprint
        stats2 = {}
        pipeline._process_article(
            db,
            {
                "source_id": "src-2",
                "original_url": "https://example.com/fp-2",
                "raw_title": "Second Headline Completely Different",
                "raw_content": body,
                "raw_language": "en",
            },
            stats2,
            seen_set=set(),
            recent_published=recent_published,
        )
        assert stats2.get("skipped_dedup") == 1
        assert db.collection("content_fingerprints").document(fp).get().to_dict()["article_id"] == first_article_id

        # Failing an article marks its fingerprint FAILED so retries aren't blocked
        fail_body = "Body that fails during processing later."
        fail_fp = content_fingerprint(fail_body)
        monkeypatch.setattr(
            pipeline,
            "process_ai_enrichment",
            lambda _d: (_ for _ in ()).throw(RuntimeError("AI error")),
        )
        stats3 = {}
        pipeline._process_article(
            db,
            {
                "source_id": "src-3",
                "original_url": "https://example.com/fp-fail",
                "raw_title": "Failing Story",
                "raw_content": fail_body,
                "raw_language": "en",
            },
            stats3,
            seen_set=set(),
            recent_published=[],
        )
        assert stats3.get("failed") == 1
        fail_fp_doc = db.collection("content_fingerprints").document(fail_fp).get().to_dict()
        assert fail_fp_doc["status"] == ArticleStatus.FAILED.value

    def test_find_fallback_image_sends_user_agent_and_cools_down_on_403(self, monkeypatch):
        import httpx
        from app.services import pipeline

        calls = []

        def fake_get(url, params=None, headers=None, timeout=None):
            calls.append({"url": url, "params": params, "headers": headers})
            req = httpx.Request("GET", url)
            resp = httpx.Response(403, request=req)
            raise httpx.HTTPStatusError("403 Forbidden", request=req, response=resp)

        monkeypatch.setattr(pipeline.httpx, "get", fake_get)
        pipeline.clear_fallback_image_cooldown()

        assert pipeline.find_fallback_image("Bengaluru Metro Expansion") is None
        assert len(calls) == 1
        assert "SamayaPatrikaBot/2.0" in calls[0]["headers"]["User-Agent"]
        assert calls[0]["params"]["gsrsearch"] == "Bengaluru Metro Expansion"

        # Cooldown active: second call makes zero HTTP requests
        assert pipeline.find_fallback_image("Another Article Title") is None
        assert len(calls) == 1

        pipeline.clear_fallback_image_cooldown()
        assert pipeline.find_fallback_image("After Cooldown Reset") is None
        assert len(calls) == 2

    def test_backfill_seen_articles_cursor_pagination_and_distinct_url_hash(self, db):
        from scripts.backfill_seen_articles import backfill_seen_articles
        from app.models import ArticleStatus
        from app.services.dedup import content_fingerprint

        fp_shared = content_fingerprint("Shared content body")
        db.collection("news_articles").document("a1").set(
            {
                "dedup_key": "dkey-1",
                "url_hash": "uhash-1",
                "content_fingerprint": fp_shared,
                "status": ArticleStatus.PUBLISHED.value,
            }
        )
        db.collection("news_articles").document("a2").set(
            {
                "dedup_key": "dkey-2",
                "url_hash": "dkey-2",
                "content_fingerprint": fp_shared,
                "status": ArticleStatus.FAILED.value,
            }
        )
        db.collection("news_articles").document("a3").set(
            {
                "dedup_key": "",
                "url_hash": "uhash-3",
                "status": ArticleStatus.PUBLISHED.value,
            }
        )

        result = backfill_seen_articles(db, batch_size=2)
        assert result["articles_scanned"] == 3
        assert db.collection("seen_articles").document("dkey-1").get().exists is True
        assert db.collection("seen_articles").document("uhash-1").get().exists is True
        assert db.collection("seen_articles").document("dkey-2").get().exists is True
        assert db.collection("seen_articles").document("uhash-3").get().exists is True
        assert (
            db.collection("content_fingerprints").document(fp_shared).get().to_dict()["status"]
            == ArticleStatus.PUBLISHED.value
        )
        marker = db.collection("system_state").document("seen_articles_backfill").get().to_dict()
        assert marker["completed"] is True
        assert marker["count"] == 3

    def test_run_pipeline_attaches_provider_warnings(self, db, monkeypatch):
        from unittest.mock import MagicMock, patch
        import httpx
        from app.config import settings
        from app.services import pipeline, summarizer, translator

        summarizer.clear_summarizer_cooldown()
        translator.clear_translator_cooldowns()
        try:
            monkeypatch.setattr(pipeline, "collect_all_articles", lambda _db: ([], {}))
            monkeypatch.setattr(settings, "summarizer_provider", "gemma")
            monkeypatch.setattr(settings, "groq_api_key", "gsk_invalid")
            monkeypatch.setattr(settings, "translation_provider", "deepl")
            monkeypatch.setattr(settings, "deepl_api_key", "deepl_invalid:fx")

            class _FakeAuthError(Exception):
                status_code = 401

            class _FakeCompletions:
                def create(self, **kwargs):
                    raise _FakeAuthError("401 Unauthorized")

            class _FakeOpenAI:
                def __init__(self, **kwargs):
                    self.chat = MagicMock(completions=_FakeCompletions())

            def _fake_httpx_post(url, **kwargs):
                req = httpx.Request("POST", url)
                if "deepl.com" in url:
                    resp = httpx.Response(403, request=req)
                    raise httpx.HTTPStatusError("403 Forbidden", request=req, response=resp)
                resp = httpx.Response(429, request=req)
                raise httpx.HTTPStatusError("429 Too Many Requests", request=req, response=resp)

            with patch("openai.OpenAI", _FakeOpenAI):
                summarizer.summarize_text(
                    "This is a sample news article with enough words to trigger the summarizer client call."
                )

            with patch("app.services.translator.httpx.post", side_effect=_fake_httpx_post):
                with pytest.raises(translator.TranslationError):
                    translator.translate_to_english("ಇದು ಕನ್ನಡ ಸುದ್ದಿ ಲೇಖನವಾಗಿದೆ", "kn")

            run = pipeline.run_pipeline(db)
            warnings = run.stats.get("provider_warnings", [])
            assert any("401" in w for w in warnings)
            assert any("deepl" in w.lower() and "403" in w for w in warnings)
            assert any("google_free" in w.lower() and "429" in w for w in warnings)
        finally:
            summarizer.clear_summarizer_cooldown()
            translator.clear_translator_cooldowns()

