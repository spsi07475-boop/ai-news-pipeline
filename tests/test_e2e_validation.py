"""
tests/test_e2e_validation.py
─────────────────────────────────────────────────────────────────────
Comprehensive end-to-end validation of the News Automation Pipeline.

Covers every checklist item requested:
  - /health → OK
  - scheduler starts + jobs registered
  - /api/v1/admin/runs shows history
  - /api/v1/admin/dashboard metrics + source_health
  - /api/v1/admin/sources with all health fields
  - source failure tracking
  - retry/backoff gate
  - failed source does NOT stop pipeline
  - auto-disable after repeated failures
  - re-enable source API
  - manual pipeline trigger
  - review queue populated after trigger
  - approve / reject flow
  - published news in /api/v1/news/
  - homepage endpoint
  - breaking news endpoint
  - category endpoint
  - search endpoint
  - slug-based article endpoint
  - image_url and is_breaking fields present
  - no duplicate articles published
  - deduplication (URL + content)

Run with:
    pytest tests/test_e2e_validation.py -v
"""

import pytest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient

import app.models
from app.database import get_db
from app.main import app
from app.models import (
    ArticleStatus, NewsArticle, NewsSource,
    PipelineRun, ReviewQueue, ReviewStatus, RunStatus,
)

# ─────────────────────────────────────────────────────────────────────
#  Shared in-memory database (entire module shares one DB)
# ─────────────────────────────────────────────────────────────────────




# ──────────────────────────────────────────────────────────────────────
#  Helpers
# ──────────────────────────────────────────────────────────────────────

def _make_source(db, name="Src", domain=None, feed_url="https://x.com/rss",
                 is_active=True, consecutive_failures=0):
    import uuid
    domain = domain or f"{uuid.uuid4().hex[:8]}.test"
    s = NewsSource(name=name, domain=domain, feed_url=feed_url,
                   is_active=is_active, consecutive_failures=consecutive_failures)
    db.add(s)
    db.flush()
    return s


def _make_published_article(db, source, title="Test Article", slug_suffix="",
                             category="Technology", is_breaking=False,
                             image_url=None, content="Some content",
                             original_published_at=None, uploaded_at=None):
    import uuid
    uid = uuid.uuid4().hex[:8] + slug_suffix
    a = NewsArticle(
        source_id=source.id,
        url_hash=uid,
        original_url=f"https://{source.domain}/{uid}",
        raw_title=title,
        title_en=title,
        content_en=content,
        summary="A summary of the article.",
        category=category,
        status=ArticleStatus.PUBLISHED,
        slug=f"{uid}-article",
        original_published_at=original_published_at,
        published_at=uploaded_at or datetime.now(timezone.utc),
        is_breaking=is_breaking,
        image_url=image_url,
        meta_description="A summary of the article.",
        og_title=title,
        canonical_url=f"https://example.com/news/{uid}-article",
    )
    a.tags = ["tag1", "tag2"]
    db.add(a)
    db.flush()
    return a


def _make_pending_article(db, source, title="Pending Article"):
    import uuid
    uid = uuid.uuid4().hex[:8]
    a = NewsArticle(
        source_id=source.id,
        url_hash=uid,
        original_url=f"https://{source.domain}/{uid}",
        raw_title=title,
        title_en=title,
        content_en="Content",
        summary="Summary",
        category="General",
        status=ArticleStatus.PENDING_REVIEW,
    )
    db.add(a)
    db.flush()
    q = ReviewQueue(article_id=a.id, status=ReviewStatus.PENDING)
    db.add(q)
    db.flush()
    return a, q


# ─────────────────────────────────────────────────────────────────────
#  1. /health
# ─────────────────────────────────────────────────────────────────────


class TestHealth:
    def test_health_returns_ok(self, client):
        r = client.get("/health")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] in ("ok", "degraded")
        assert body["db_ok"] is True
        assert "version" in body

    def test_root_links(self, client):
        r = client.get("/")
        assert r.status_code == 200
        body = r.json()
        assert "admin" in body
        assert "news" in body
        assert "health" in body


# ─────────────────────────────────────────────────────────────────────
#  2. Scheduler
# ─────────────────────────────────────────────────────────────────────


class TestScheduler:
    def test_scheduler_status_endpoint(self, client):
        r = client.get("/api/v1/admin/scheduler/status")
        assert r.status_code == 200
        body = r.json()
        assert "running" in body
        assert "jobs" in body
        assert isinstance(body["jobs"], list)

    def test_news_pipeline_job_registered(self, client):
        r = client.get("/api/v1/admin/scheduler/status")
        jobs = r.json()["jobs"]
        job_ids = [j["id"] for j in jobs]
        assert "news_pipeline" in job_ids

    def test_scheduler_job_has_next_run_time(self, client):
        r = client.get("/api/v1/admin/scheduler/status")
        jobs = {j["id"]: j for j in r.json()["jobs"]}
        # next_run_time may be None if scheduler isn't running in test, but key exists
        assert "next_run_time" in jobs.get("news_pipeline", {})


# ─────────────────────────────────────────────────────────────────────
#  3. Admin runs + dashboard
# ─────────────────────────────────────────────────────────────────────


class TestAdminMetrics:
    def test_runs_returns_list(self, client):
        r = client.get("/api/v1/admin/runs")
        assert r.status_code == 200
        assert isinstance(r.json(), list)

    def test_dashboard_structure(self, client):
        r = client.get("/api/v1/admin/dashboard")
        assert r.status_code == 200
        body = r.json()
        assert "metrics" in body
        assert "source_health" in body

    def test_dashboard_metrics_fields(self, client):
        r = client.get("/api/v1/admin/dashboard")
        m = r.json()["metrics"]
        for field in ["total_runs", "successful_runs", "failed_runs",
                      "partial_runs", "success_rate_percentage", "avg_execution_time_ms"]:
            assert field in m, f"Missing dashboard field: {field}"

    def test_dashboard_source_health_fields(self, client):
        r = client.get("/api/v1/admin/dashboard")
        sh = r.json()["source_health"]
        for field in ["total", "active", "degraded", "disabled", "sources"]:
            assert field in sh, f"Missing source_health field: {field}"

    def test_dashboard_counts_consistent(self, client):
        r = client.get("/api/v1/admin/dashboard")
        sh = r.json()["source_health"]
        assert sh["active"] + sh["degraded"] + sh["disabled"] == sh["total"]

    def test_runs_after_trigger(self, client, db):
        """Trigger pipeline (all feeds mocked out) and verify a run record is created."""
        src = _make_source(db, name="TriggerTest")
        db.commit()

        with patch("app.services.collector._fetch_feed", return_value=([], None)):
            r = client.post("/api/v1/admin/trigger")
        assert r.status_code == 202
        run_id = r.json()["run_id"]

        r2 = client.get("/api/v1/admin/runs")
        run_ids = [run["id"] for run in r2.json()]
        assert run_id in run_ids

    def test_dashboard_success_rate_after_run(self, client, db):
        db.add(PipelineRun(status=RunStatus.SUCCESS, execution_time_ms=120.0))
        db.commit()
        r = client.get("/api/v1/admin/dashboard")
        m = r.json()["metrics"]
        assert m["total_runs"] > 0
        assert m["success_rate_percentage"] >= 0.0


# ─────────────────────────────────────────────────────────────────────
#  4. /api/v1/admin/sources — health fields
# ─────────────────────────────────────────────────────────────────────


class TestAdminSources:
    def test_sources_returns_sources_key(self, client):
        r = client.get("/api/v1/admin/sources")
        assert r.status_code == 200
        assert "sources" in r.json()

    def test_sources_has_all_health_fields(self, client, db):
        src = _make_source(db, name="HealthFieldsSrc")
        db.commit()
        r = client.get("/api/v1/admin/sources")
        sources = {s["name"]: s for s in r.json()["sources"]}
        assert "HealthFieldsSrc" in sources
        s = sources["HealthFieldsSrc"]
        required = [
            "id", "name", "domain", "feed_url", "is_active", "health_status",
            "last_fetched", "last_success_at", "last_failure_at",
            "last_failure_reason", "consecutive_failures", "retry_count",
        ]
        for f in required:
            assert f in s, f"Missing field: {f}"

    def test_health_status_values(self, client, db):
        src_a = _make_source(db, name="E2E Active")
        src_d = _make_source(db, name="E2E Degraded", consecutive_failures=2)
        src_x = _make_source(db, name="E2E Disabled", is_active=False)
        db.commit()

        r = client.get("/api/v1/admin/sources")
        by_name = {s["name"]: s for s in r.json()["sources"]}
        assert by_name["E2E Active"]["health_status"] == "active"
        assert by_name["E2E Degraded"]["health_status"] == "degraded"
        assert by_name["E2E Disabled"]["health_status"] == "disabled"


# ─────────────────────────────────────────────────────────────────────
#  5. Source failure tracking
# ─────────────────────────────────────────────────────────────────────


class TestFailureTracking:
    def test_failure_fields_populated(self, db):
        from app.services.monitoring import record_source_failure
        src = _make_source(db, name="FailTrack")
        record_source_failure(db, src, "Connection refused")
        assert src.consecutive_failures == 1
        assert src.retry_count == 1
        assert src.last_failure_reason == "Connection refused"
        assert src.last_failure_at is not None

    def test_success_resets_consecutive_failures(self, db):
        from app.services.monitoring import record_source_failure, record_source_success
        src = _make_source(db, name="SuccessReset")
        record_source_failure(db, src, "err")
        record_source_failure(db, src, "err")
        record_source_success(db, src)
        assert src.consecutive_failures == 0
        assert src.last_success_at is not None
        assert src.last_failure_reason is None
        # Lifetime retry count preserved
        assert src.retry_count == 2

    def test_collect_records_failure_on_error(self, db):
        from app.services import collector
        src = _make_source(db, name="CollectFail")
        db.commit()
        with patch.object(collector, "_fetch_feed", return_value=([], "HTTP 503")):
            _, stats = collector.collect_all_articles(db)
        assert stats[src.name]["failed"] == 1
        db.refresh(src)
        assert src.consecutive_failures >= 1
        assert "HTTP 503" in src.last_failure_reason


# ─────────────────────────────────────────────────────────────────────
#  6. Retry / backoff
# ─────────────────────────────────────────────────────────────────────


class TestRetryBackoff:
    def test_backoff_skips_source_within_window(self, db):
        from app.services.collector import _should_fetch
        src = _make_source(db, is_active=True, consecutive_failures=1)
        src.last_failure_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.flush()
        assert _should_fetch(src) is False

    def test_backoff_allows_after_window(self, db):
        from app.services.collector import _should_fetch
        src = _make_source(db, is_active=True, consecutive_failures=1)
        src.last_failure_at = datetime.now(timezone.utc) - timedelta(minutes=20)
        db.flush()
        assert _should_fetch(src) is True

    def test_inactive_source_skipped(self, db):
        from app.services.collector import _should_fetch
        src = _make_source(db, is_active=False)
        assert _should_fetch(src) is False

    def test_increasing_backoff_exponent(self, db):
        """Verify 2-failure backoff > 1-failure backoff."""
        from app.services.collector import _should_fetch, BACKOFF_BASE_MINUTES
        now = datetime.now(timezone.utc)

        # 1 failure → 15 min backoff; 7 min elapsed → skip
        src1 = _make_source(db, is_active=True, consecutive_failures=1)
        src1.last_failure_at = now - timedelta(minutes=7)

        # 2 failures → 30 min backoff; 20 min elapsed → skip
        src2 = _make_source(db, is_active=True, consecutive_failures=2)
        src2.last_failure_at = now - timedelta(minutes=20)
        db.flush()

        assert _should_fetch(src1) is False
        assert _should_fetch(src2) is False


# ─────────────────────────────────────────────────────────────────────
#  7. Pipeline isolation — bad source does not stop pipeline
# ─────────────────────────────────────────────────────────────────────


class TestPipelineIsolation:
    def test_bad_source_does_not_stop_pipeline(self, db):
        from app.services import collector
        good = _make_source(db, name="E2E Good", domain="e2egood.test")
        bad  = _make_source(db, name="E2E Bad",  domain="e2ebad.test")
        db.commit()

        good_articles = [{
            "source_id": good.id,
            "original_url": "https://e2egood.test/story-e2e",
            "raw_title": "Good Story",
            "raw_content": "body",
            "raw_language": "en",
            "published_at": None,
            "image_url": None,
        }]

        def fake_fetch(source):
            if source.id == bad.id:
                raise RuntimeError("E2E simulated crash")
            return good_articles, None

        with patch.object(collector, "_fetch_feed", side_effect=fake_fetch):
            articles, stats = collector.collect_all_articles(db)

        # Good source delivered articles
        assert any(a["source_id"] == good.id for a in articles)
        # Bad source tracked as failed
        assert stats[bad.name]["failed"] == 1
        db.refresh(bad)
        assert bad.consecutive_failures >= 1

    def test_error_string_also_does_not_stop(self, db):
        from app.services import collector
        good = _make_source(db, name="E2E Good2", domain="e2egood2.test")
        bad  = _make_source(db, name="E2E Bad2",  domain="e2ebad2.test")
        db.commit()

        def fake_fetch(source):
            if source.id == bad.id:
                return [], "Timeout"
            return [{"source_id": good.id, "original_url": "https://e2egood2.test/x",
                     "raw_title": "G", "raw_content": None,
                     "raw_language": "en", "published_at": None, "image_url": None}], None

        with patch.object(collector, "_fetch_feed", side_effect=fake_fetch):
            articles, stats = collector.collect_all_articles(db)

        assert any(a["source_id"] == good.id for a in articles)
        assert stats[bad.name]["failed"] == 1


# ─────────────────────────────────────────────────────────────────────
#  8. Auto-disable after repeated failures
# ─────────────────────────────────────────────────────────────────────


class TestAutoDisable:
    def test_auto_disable_at_threshold(self, db):
        from app.services.monitoring import (
            record_source_failure, auto_disable_if_needed, MAX_CONSECUTIVE_FAILURES
        )
        src = _make_source(db, name="AutoDisable")
        for _ in range(MAX_CONSECUTIVE_FAILURES):
            record_source_failure(db, src, "fail")
        disabled = auto_disable_if_needed(db, src)
        assert disabled is True
        assert src.is_active is False
        assert src.health_status == "disabled"

    def test_not_disabled_below_threshold(self, db):
        from app.services.monitoring import (
            record_source_failure, auto_disable_if_needed, MAX_CONSECUTIVE_FAILURES
        )
        src = _make_source(db, name="NotDisabled")
        for _ in range(MAX_CONSECUTIVE_FAILURES - 1):
            record_source_failure(db, src, "fail")
        disabled = auto_disable_if_needed(db, src)
        assert disabled is False
        assert src.is_active is True

    def test_collect_auto_disables_source(self, db):
        from app.services import collector
        from app.services.monitoring import MAX_CONSECUTIVE_FAILURES
        src = _make_source(db, name="AutoDisableCollect")
        src.consecutive_failures = MAX_CONSECUTIVE_FAILURES - 1
        db.commit()

        with patch.object(collector, "_fetch_feed", return_value=([], "Connection refused")):
            _, stats = collector.collect_all_articles(db)

        db.refresh(src)
        assert src.is_active is False
        assert stats[src.name]["auto_disabled"] is True


# ─────────────────────────────────────────────────────────────────────
#  9. Re-enable source API
# ─────────────────────────────────────────────────────────────────────


class TestReenableAPI:
    def test_reenable_resets_failures(self, db, client):
        src = _make_source(db, name="ReenableE2E", is_active=False,
                           consecutive_failures=5)
        db.commit()
        r = client.post(f"/api/v1/admin/sources/{src.id}/enable")
        assert r.status_code == 200
        assert "re-enabled" in r.json()["message"].lower()
        db.refresh(src)
        assert src.is_active is True
        assert src.consecutive_failures == 0
        assert src.health_status == "active"

    def test_reenable_404_for_missing(self, client):
        r = client.post("/api/v1/admin/sources/999999/enable")
        assert r.status_code == 404

    def test_disable_active_source(self, db, client):
        src = _make_source(db, name="ManualDisable", is_active=True)
        db.commit()
        r = client.post(f"/api/v1/admin/sources/{src.id}/disable")
        assert r.status_code == 200
        db.refresh(src)
        assert src.is_active is False


# ─────────────────────────────────────────────────────────────────────
#  10. Manual pipeline trigger
# ─────────────────────────────────────────────────────────────────────


class TestPipelineTrigger:
    def test_trigger_returns_run_id(self, client):
        with patch("app.services.collector._fetch_feed", return_value=([], None)):
            r = client.post("/api/v1/admin/trigger")
        assert r.status_code == 202
        body = r.json()
        assert "run_id" in body
        assert isinstance(body["run_id"], str)
        assert body["triggered_by"] == "api"

    def test_trigger_creates_pipeline_run(self, client, db):
        before_count = db.query(PipelineRun).count()
        with patch("app.services.collector._fetch_feed", return_value=([], None)):
            r = client.post("/api/v1/admin/trigger")
        assert r.status_code == 202
        after_count = db.query(PipelineRun).count()
        assert after_count == before_count + 1

    def test_trigger_run_in_admin_runs(self, client):
        with patch("app.services.collector._fetch_feed", return_value=([], None)):
            r = client.post("/api/v1/admin/trigger")
        run_id = r.json()["run_id"]
        r2 = client.get("/api/v1/admin/runs")
        ids = [run["id"] for run in r2.json()]
        assert run_id in ids


# ─────────────────────────────────────────────────────────────────────
#  11. Review queue populated + approve/reject
# ─────────────────────────────────────────────────────────────────────


class TestReviewQueue:
    def test_review_queue_endpoint(self, client):
        r = client.get("/api/v1/admin/queue")
        assert r.status_code == 200
        body = r.json()
        assert "total" in body
        assert "items" in body

    def test_review_queue_contains_pending_items(self, db, client):
        src = _make_source(db, name="QueueSrc")
        article, q = _make_pending_article(db, src, title="Queue Test Article")
        db.commit()

        r = client.get("/api/v1/admin/queue")
        assert r.json()["total"] >= 1
        queue_items = r.json()["items"]
        titles = [item["article_title"] for item in queue_items]
        assert "Queue Test Article" in titles
        item = next(item for item in queue_items if item["article_title"] == "Queue Test Article")
        assert item["article_content"] == "Content"
        assert item["original_url"].startswith("https://")
        assert item["published_at"] is not None

    def test_approve_item(self, db, client):
        src = _make_source(db, name="ApproveSrc")
        article, q = _make_pending_article(db, src, title="Approvable Article")
        db.commit()

        r = client.post(f"/api/v1/admin/queue/{q.id}/approve",
                        json={"is_breaking": True, "notes": "Looks good"})
        assert r.status_code == 200
        assert "approved" in r.json()["message"].lower()

        db.refresh(article)
        assert article.status == ArticleStatus.PUBLISHED
        assert article.is_breaking is True
        assert article.slug is not None

    def test_reject_item(self, db, client):
        src = _make_source(db, name="RejectSrc")
        article, q = _make_pending_article(db, src, title="Rejectable Article")
        db.commit()

        r = client.post(f"/api/v1/admin/queue/{q.id}/reject",
                        json={"notes": "Low quality"})
        assert r.status_code == 200
        db.refresh(article)
        assert article.status == ArticleStatus.REJECTED

    def test_approve_makes_article_appear_in_news(self, db, client):
        src = _make_source(db, name="AppearSrc")
        article, q = _make_pending_article(db, src, title="Appearing Article")
        db.commit()

        client.post(f"/api/v1/admin/queue/{q.id}/approve", json={"is_breaking": False})
        db.refresh(article)

        r = client.get("/api/v1/news/")
        assert r.status_code == 200
        urls = [a["original_url"] for a in r.json()["items"]]
        assert article.original_url in urls

    def test_reject_removes_from_queue(self, db, client):
        src = _make_source(db, name="RejectQSrc")
        article, q = _make_pending_article(db, src)
        db.commit()

        client.post(f"/api/v1/admin/queue/{q.id}/reject", json={})
        db.refresh(q)
        assert q.status == ReviewStatus.REJECTED


# ─────────────────────────────────────────────────────────────────────
#  12. Public news endpoints
# ─────────────────────────────────────────────────────────────────────


class TestNewsEndpoints:
    @pytest.fixture(autouse=True)
    def _seed(self, db):
        """Seed a diverse set of published articles for all news tests.
        Uses a unique domain per invocation to avoid UNIQUE constraint errors
        across multiple test runs against the module-scoped database.
        """
        import uuid
        unique_domain = f"newsseed-{uuid.uuid4().hex[:8]}.test"
        src = _make_source(db, name=f"NewsSeedSrc-{uuid.uuid4().hex[:6]}",
                           domain=unique_domain)
        self.src = src
        self.art_tech = _make_published_article(
            db, src, title="AI Breakthrough 2026", category="Technology",
            image_url="https://img.test/ai.jpg", slug_suffix=uuid.uuid4().hex[:6]
        )
        self.art_break = _make_published_article(
            db, src, title="Breaking: Major Event", category="World",
            is_breaking=True, slug_suffix=uuid.uuid4().hex[:6]
        )
        self.art_sport = _make_published_article(
            db, src, title="Football Championship Finals", category="Sports",
            slug_suffix=uuid.uuid4().hex[:6]
        )
        db.commit()

    def test_list_published_articles(self, client):
        r = client.get("/api/v1/news/")
        assert r.status_code == 200
        body = r.json()
        assert body["total"] > 0
        assert len(body["items"]) > 0
        assert "page" in body
        assert "page_size" in body

    def test_news_item_has_required_fields(self, client):
        r = client.get("/api/v1/news/")
        item = r.json()["items"][0]
        for field in ["id", "title", "summary", "category", "image_url",
                      "is_breaking", "source_name", "source_domain",
                      "original_url", "original_published_at", "published_at", "uploaded_at"]:
            assert field in item, f"Missing field: {field}"

    def test_public_time_uses_source_publish_time_not_pipeline_time(self, client, db):
        src = _make_source(db, name="The Hindu", domain="thehindu.test")
        source_time = datetime.now(timezone.utc) - timedelta(days=1)
        pipeline_time = source_time + timedelta(minutes=20)
        article = _make_published_article(
            db,
            src,
            title="Source Time Article",
            slug_suffix="source-time",
            original_published_at=source_time,
            uploaded_at=pipeline_time,
        )
        db.commit()

        response = client.get(f"/api/v1/news/article/{article.slug}")

        assert response.status_code == 200
        body = response.json()
        assert body["published_at"] == source_time.isoformat().replace("+00:00", "Z")
        assert body["original_published_at"] == source_time.isoformat().replace("+00:00", "Z")
        assert body["uploaded_at"] == pipeline_time.isoformat().replace("+00:00", "Z")

    def test_recent_app_publication_is_visible_when_source_date_is_old(self, client, db):
        src = _make_source(db, name="Delayed RSS", domain="delayed-rss.test")
        article = _make_published_article(
            db,
            src,
            title="Recently approved older-source story",
            slug_suffix="recent-app-publication",
            original_published_at=datetime.now(timezone.utc) - timedelta(days=10),
            uploaded_at=datetime.now(timezone.utc),
        )
        db.commit()

        response = client.get(f"/api/v1/news/article/{article.slug}")

        assert response.status_code == 200

    def test_image_url_field_present(self, client, db):
        r = client.get("/api/v1/news/")
        items = {a["title"]: a for a in r.json()["items"]}
        # AI article has image_url
        if "AI Breakthrough 2026" in items:
            assert items["AI Breakthrough 2026"]["image_url"] is not None

    def test_is_breaking_field_present(self, client):
        r = client.get("/api/v1/news/")
        items = {a["title"]: a for a in r.json()["items"]}
        if "Breaking: Major Event" in items:
            assert items["Breaking: Major Event"]["is_breaking"] is True

    def test_homepage_endpoint(self, client):
        r = client.get("/api/v1/news/homepage")
        assert r.status_code == 200
        body = r.json()
        assert "breaking" in body
        assert "latest" in body
        assert isinstance(body["breaking"], list)
        assert isinstance(body["latest"], list)

    def test_homepage_breaking_items_are_breaking(self, client):
        r = client.get("/api/v1/news/homepage")
        for item in r.json()["breaking"]:
            assert item["is_breaking"] is True

    def test_homepage_latest_items_not_breaking(self, client):
        r = client.get("/api/v1/news/homepage")
        for item in r.json()["latest"]:
            assert item["is_breaking"] is False

    def test_breaking_news_endpoint(self, client):
        r = client.get("/api/v1/news/breaking")
        assert r.status_code == 200
        body = r.json()
        assert "total" in body
        # All returned items are breaking
        for item in body["items"]:
            assert item["is_breaking"] is True

    def test_category_endpoint(self, client):
        r = client.get("/api/v1/news/category/technology")
        assert r.status_code == 200
        body = r.json()
        for item in body["items"]:
            assert item["category"] == "Technology"

    def test_category_empty_returns_empty(self, client):
        r = client.get("/api/v1/news/category/nonexistentcat")
        assert r.status_code == 200
        assert r.json()["total"] == 0

    def test_search_endpoint(self, client):
        r = client.get("/api/v1/news/search?q=AI")
        assert r.status_code == 200
        body = r.json()
        assert "total" in body
        assert "items" in body

    def test_search_finds_articles(self, client):
        r = client.get("/api/v1/news/search?q=Breakthrough")
        body = r.json()
        titles = [a["title"] for a in body["items"]]
        assert any("Breakthrough" in t for t in titles)

    def test_search_too_short_query(self, client):
        r = client.get("/api/v1/news/search?q=a")
        assert r.status_code == 422  # Pydantic min_length=2 validation

    def test_slug_article_endpoint(self, client, db):
        slug = self.art_tech.slug
        r = client.get(f"/api/v1/news/article/{slug}")
        assert r.status_code == 200
        body = r.json()
        assert body["slug"] == slug
        assert "content" in body
        assert "meta_description" in body
        assert "og_title" in body
        assert "canonical_url" in body

    def test_slug_404_for_missing(self, client):
        r = client.get("/api/v1/news/article/this-slug-does-not-exist")
        assert r.status_code == 404

    def test_pagination_works(self, client):
        r1 = client.get("/api/v1/news/?page=1&page_size=2")
        r2 = client.get("/api/v1/news/?page=2&page_size=2")
        assert r1.status_code == 200
        assert r2.status_code == 200
        ids1 = [a["id"] for a in r1.json()["items"]]
        ids2 = [a["id"] for a in r2.json()["items"]]
        # No overlap between pages (if enough articles exist)
        if ids1 and ids2:
            assert not set(ids1) & set(ids2)


# ─────────────────────────────────────────────────────────────────────
#  13. No duplicate articles published
# ─────────────────────────────────────────────────────────────────────


class TestDeduplication:
    def test_url_dedup_prevents_duplicate_articles(self, db):
        from app.services.dedup import url_already_seen, url_hash
        src = _make_source(db, name="DedupSrc")
        a = NewsArticle(
            source_id=src.id,
            url_hash=url_hash("https://dedup.test/story-1"),
            original_url="https://dedup.test/story-1",
            raw_title="Dedup Story",
            status=ArticleStatus.PUBLISHED,
        )
        db.add(a)
        db.flush()
        assert url_already_seen(db, "https://dedup.test/story-1") is True
        assert url_already_seen(db, "https://dedup.test/story-new") is False

    def test_content_fingerprint_dedup(self, db):
        from app.services.dedup import content_fingerprint, content_already_seen
        src = _make_source(db, name="ContentDedupSrc")
        fp = content_fingerprint("This is unique dedup content for e2e test.")
        a = NewsArticle(
            source_id=src.id,
            url_hash="uniquededuphash" + "x" * 49,
            original_url="https://dedup2.test/unique",
            raw_title="Unique Content Article",
            content_fingerprint=fp,
            status=ArticleStatus.PUBLISHED,
        )
        db.add(a)
        db.flush()
        assert content_already_seen(db, fp) is True

    def test_published_articles_have_unique_slugs(self, db, client):
        r = client.get("/api/v1/news/")
        slugs = [a["slug"] for a in r.json()["items"] if a["slug"]]
        assert len(slugs) == len(set(slugs)), "Duplicate slugs found in published articles"

    def test_published_articles_have_unique_urls(self, db, client):
        r = client.get("/api/v1/news/")
        urls = [a["original_url"] for a in r.json()["items"]]
        assert len(urls) == len(set(urls)), "Duplicate original URLs in published articles"
