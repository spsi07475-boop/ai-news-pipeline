"""
tests/test_reliability.py
─────────────────────────────────────────────────────────────────────
Tests for source reliability and failure handling.

Covers
------
- record_source_failure  — fields populated correctly
- record_source_success  — counters reset
- auto_disable_if_needed — disabled after MAX_CONSECUTIVE_FAILURES
- auto_disable not early  — stays active below threshold
- re-enable via admin API — POST /enable resets failures
- disable via admin API   — POST /disable deactivates source
- pipeline isolation      — bad source does NOT stop pipeline
- backoff gate            — _should_fetch skips source in backoff window
- dashboard source_health block present
- /sources endpoint has all new health fields

Run with:
    pytest tests/test_reliability.py -v
"""

import pytest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch, MagicMock

from fastapi.testclient import TestClient

import app.models  # registers ORM on Base.metadata
from app.database import get_db
from app.main import app
from app.models import NewsSource

# ─────────────────────────────────────────────────────────────────────
#  Shared in-memory database
# ─────────────────────────────────────────────────────────────────────



def _make_source(
    db,
    name="Test Source",
    domain=None,
    feed_url="https://example.com/feed",
    is_active=True,
    consecutive_failures=0,
) -> NewsSource:
    import uuid

    domain = domain or f"{uuid.uuid4().hex}.com"
    src = NewsSource(
        name=name,
        domain=domain,
        feed_url=feed_url,
        is_active=is_active,
        consecutive_failures=consecutive_failures,
    )
    db.add(src)
    db.flush()
    return src


# ─────────────────────────────────────────────────────────────────────
#  1. record_source_failure — fields populated correctly
# ─────────────────────────────────────────────────────────────────────


class TestRecordSourceFailure:
    def test_increments_consecutive_failures(self, db):
        from app.services.monitoring import record_source_failure

        src = _make_source(db)
        assert src.consecutive_failures == 0

        record_source_failure(db, src, "Connection refused")
        assert src.consecutive_failures == 1
        assert src.retry_count == 1

    def test_stores_reason(self, db):
        from app.services.monitoring import record_source_failure

        src = _make_source(db)
        record_source_failure(db, src, "HTTP 503")
        assert src.last_failure_reason == "HTTP 503"

    def test_sets_last_failure_at(self, db):
        from app.services.monitoring import record_source_failure

        src = _make_source(db)
        before = datetime.now(timezone.utc)
        record_source_failure(db, src, "Timeout")
        after = datetime.now(timezone.utc)
        assert src.last_failure_at is not None
        ts = src.last_failure_at
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        assert before <= ts <= after

    def test_multiple_failures_accumulate(self, db):
        from app.services.monitoring import record_source_failure

        src = _make_source(db)
        for i in range(3):
            record_source_failure(db, src, f"Error {i}")
        assert src.consecutive_failures == 3
        assert src.retry_count == 3
        assert src.last_failure_reason == "Error 2"

    def test_reason_truncated_at_1000_chars(self, db):
        from app.services.monitoring import record_source_failure

        src = _make_source(db)
        long_reason = "x" * 2000
        record_source_failure(db, src, long_reason)
        assert len(src.last_failure_reason) == 1000


# ─────────────────────────────────────────────────────────────────────
#  2. record_source_success — counters reset
# ─────────────────────────────────────────────────────────────────────


class TestRecordSourceSuccess:
    def test_resets_consecutive_failures(self, db):
        from app.services.monitoring import record_source_failure, record_source_success

        src = _make_source(db)
        record_source_failure(db, src, "oops")
        record_source_failure(db, src, "oops again")
        assert src.consecutive_failures == 2

        record_source_success(db, src)
        assert src.consecutive_failures == 0

    def test_clears_failure_reason(self, db):
        from app.services.monitoring import record_source_failure, record_source_success

        src = _make_source(db)
        record_source_failure(db, src, "bad gateway")
        record_source_success(db, src)
        assert src.last_failure_reason is None

    def test_sets_last_success_at(self, db):
        from app.services.monitoring import record_source_success

        src = _make_source(db)
        before = datetime.now(timezone.utc)
        record_source_success(db, src)
        after = datetime.now(timezone.utc)
        assert src.last_success_at is not None
        ts = src.last_success_at
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        assert before <= ts <= after

    def test_retry_count_not_reset_on_success(self, db):
        """retry_count is a lifetime counter; success does not reset it."""
        from app.services.monitoring import record_source_failure, record_source_success

        src = _make_source(db)
        record_source_failure(db, src, "err")
        record_source_failure(db, src, "err")
        record_source_success(db, src)
        assert src.retry_count == 2  # lifetime retries preserved


# ─────────────────────────────────────────────────────────────────────
#  3. auto_disable_if_needed — disabled after threshold
# ─────────────────────────────────────────────────────────────────────


class TestAutoDisable:
    def test_disabled_at_max_failures(self, db):
        from app.services.monitoring import auto_disable_if_needed, record_source_failure
        from app.services.monitoring import MAX_CONSECUTIVE_FAILURES

        src = _make_source(db)
        for _ in range(MAX_CONSECUTIVE_FAILURES):
            record_source_failure(db, src, "fail")

        result = auto_disable_if_needed(db, src)
        assert result is True
        assert src.is_active is False

    def test_not_disabled_below_threshold(self, db):
        from app.services.monitoring import auto_disable_if_needed, record_source_failure
        from app.services.monitoring import MAX_CONSECUTIVE_FAILURES

        src = _make_source(db)
        for _ in range(MAX_CONSECUTIVE_FAILURES - 1):
            record_source_failure(db, src, "fail")

        result = auto_disable_if_needed(db, src)
        assert result is False
        assert src.is_active is True

    def test_already_disabled_returns_false(self, db):
        from app.services.monitoring import auto_disable_if_needed

        src = _make_source(db, is_active=False, consecutive_failures=10)
        # Already disabled — auto_disable_if_needed returns False (nothing to do)
        result = auto_disable_if_needed(db, src)
        assert result is False

    def test_custom_max_failures(self, db):
        from app.services.monitoring import auto_disable_if_needed, record_source_failure

        src = _make_source(db)
        record_source_failure(db, src, "fail")
        record_source_failure(db, src, "fail")

        result = auto_disable_if_needed(db, src, max_failures=2)
        assert result is True
        assert src.is_active is False


# ─────────────────────────────────────────────────────────────────────
#  4. health_status property
# ─────────────────────────────────────────────────────────────────────


class TestHealthStatus:
    def test_active_when_no_failures(self, db):
        src = _make_source(db)
        assert src.health_status == "active"

    def test_degraded_when_some_failures(self, db):
        src = _make_source(db, consecutive_failures=2)
        assert src.health_status == "degraded"

    def test_disabled_when_inactive(self, db):
        src = _make_source(db, is_active=False)
        assert src.health_status == "disabled"


# ─────────────────────────────────────────────────────────────────────
#  5. Re-enable source via admin API
# ─────────────────────────────────────────────────────────────────────


class TestReenableSource:
    def test_enable_disabled_source(self, db, client):
        src = _make_source(db, is_active=False, consecutive_failures=5)
        db.commit()

        resp = client.post(f"/api/v1/admin/sources/{src.id}/enable")
        assert resp.status_code == 200
        body = resp.json()
        assert "re-enabled" in body["message"].lower()
        assert body["health_status"] == "active"

        db.refresh(src)
        assert src.is_active is True
        assert src.consecutive_failures == 0

    def test_enable_already_active_source(self, db, client):
        src = _make_source(db, is_active=True)
        db.commit()

        resp = client.post(f"/api/v1/admin/sources/{src.id}/enable")
        assert resp.status_code == 200
        assert "already active" in resp.json()["message"].lower()

    def test_enable_nonexistent_source(self, client):
        resp = client.post("/api/v1/admin/sources/99999/enable")
        assert resp.status_code == 404


# ─────────────────────────────────────────────────────────────────────
#  6. Disable source via admin API
# ─────────────────────────────────────────────────────────────────────


class TestDisableSource:
    def test_disable_active_source(self, db, client):
        src = _make_source(db, is_active=True)
        db.commit()

        resp = client.post(f"/api/v1/admin/sources/{src.id}/disable")
        assert resp.status_code == 200
        assert "disabled" in resp.json()["message"].lower()

        db.refresh(src)
        assert src.is_active is False

    def test_disable_already_disabled_source(self, db, client):
        src = _make_source(db, is_active=False)
        db.commit()

        resp = client.post(f"/api/v1/admin/sources/{src.id}/disable")
        assert resp.status_code == 200
        assert "already disabled" in resp.json()["message"].lower()

    def test_disable_nonexistent_source(self, client):
        resp = client.post("/api/v1/admin/sources/99999/disable")
        assert resp.status_code == 404


# ─────────────────────────────────────────────────────────────────────
#  7. Pipeline isolation — bad source does NOT stop pipeline
# ─────────────────────────────────────────────────────────────────────


class TestPipelineIsolation:
    def test_pipeline_continues_when_one_source_fails(self, db):
        """
        Mock _fetch_feed so that the first source raises an exception
        and the second returns valid articles. collect_all_articles must
        still return articles from the healthy source.
        """
        from app.services import collector

        good_src = _make_source(db, name="Good Source", feed_url="https://good.com/rss")
        bad_src = _make_source(db, name="Bad Source", feed_url="https://bad.com/rss")
        db.commit()

        good_articles = [
            {
                "source_id": good_src.id,
                "original_url": "https://good.com/article/1",
                "raw_title": "Good Article",
                "raw_content": "Content here",
                "raw_language": "en",
                "published_at": None,
                "image_url": None,
            }
        ]

        def fake_fetch(source):
            if source.id == bad_src.id:
                raise RuntimeError("Simulated network crash")
            return good_articles, None

        with patch.object(collector, "_fetch_feed", side_effect=fake_fetch):
            articles, stats = collector.collect_all_articles(db)

        # Pipeline returned articles from the good source
        assert any(a["source_id"] == good_src.id for a in articles)
        # Bad source recorded a failure in stats
        assert stats[bad_src.name]["failed"] == 1
        # Bad source got a failure reason recorded
        db.refresh(bad_src)
        assert bad_src.consecutive_failures >= 1
        assert bad_src.last_failure_reason is not None

    def test_collect_isolates_http_error(self, db):
        """A source that returns an error string from _fetch_feed is recorded as a failure."""
        from app.services import collector

        src = _make_source(db, name="HTTP Error Source")
        db.commit()

        with patch.object(
            collector, "_fetch_feed", return_value=([], "HTTP 503 Service Unavailable")
        ):
            articles, stats = collector.collect_all_articles(db)

        assert stats[src.name]["failed"] == 1
        db.refresh(src)
        assert src.consecutive_failures >= 1


# ─────────────────────────────────────────────────────────────────────
#  8. Backoff gate — _should_fetch skips source in backoff window
# ─────────────────────────────────────────────────────────────────────


class TestBackoffGate:
    def test_should_fetch_skips_in_backoff_window(self, db):
        from app.services.collector import _should_fetch

        now = datetime.now(timezone.utc)
        src = _make_source(
            db, is_active=True, consecutive_failures=1
        )
        # Simulate last failure just happened (within backoff window)
        src.last_failure_at = now - timedelta(minutes=1)
        db.flush()

        # First failure → backoff = 15 min. Only 1 min elapsed → skip.
        assert _should_fetch(src) is False

    def test_should_fetch_after_backoff_window(self, db):
        from app.services.collector import _should_fetch

        now = datetime.now(timezone.utc)
        src = _make_source(
            db, is_active=True, consecutive_failures=1
        )
        # Simulate last failure 20 minutes ago (past 15-min window)
        src.last_failure_at = now - timedelta(minutes=20)
        db.flush()

        assert _should_fetch(src) is True

    def test_inactive_source_never_fetched(self, db):
        from app.services.collector import _should_fetch

        src = _make_source(db, is_active=False)
        assert _should_fetch(src) is False


# ─────────────────────────────────────────────────────────────────────
#  9. Dashboard source_health block
# ─────────────────────────────────────────────────────────────────────


class TestDashboardSourceHealth:
    def test_dashboard_has_source_health(self, client):
        resp = client.get("/api/v1/admin/dashboard")
        assert resp.status_code == 200
        body = resp.json()
        assert "source_health" in body
        sh = body["source_health"]
        assert "total" in sh
        assert "active" in sh
        assert "degraded" in sh
        assert "disabled" in sh
        assert "sources" in sh
        assert isinstance(sh["sources"], list)

    def test_dashboard_health_counts_consistent(self, db, client):
        """active + degraded + disabled should equal total."""
        resp = client.get("/api/v1/admin/dashboard")
        sh = resp.json()["source_health"]
        assert sh["active"] + sh["degraded"] + sh["disabled"] == sh["total"]

    def test_degraded_source_appears_in_dashboard(self, db, client):
        from app.services.monitoring import record_source_failure

        src = _make_source(db, name="Degraded Dashboard Test")
        record_source_failure(db, src, "temporary error")
        db.commit()

        resp = client.get("/api/v1/admin/dashboard")
        sh = resp.json()["source_health"]
        assert sh["degraded"] >= 1

        names = [s["name"] for s in sh["sources"]]
        assert "Degraded Dashboard Test" in names


# ─────────────────────────────────────────────────────────────────────
#  10. /sources endpoint has all new health fields
# ─────────────────────────────────────────────────────────────────────


class TestSourcesEndpointFields:
    def test_sources_returns_health_fields(self, db, client):
        _make_source(db, name="Field Check Source")
        db.commit()

        resp = client.get("/api/v1/admin/sources")
        assert resp.status_code == 200
        sources = resp.json()["sources"]
        assert len(sources) > 0

        # Verify all required fields are present on at least one source
        src = next((s for s in sources if s["name"] == "Field Check Source"), None)
        assert src is not None

        required_fields = [
            "id", "name", "domain", "feed_url", "is_active",
            "health_status", "last_fetched", "last_success_at",
            "last_failure_at", "last_failure_reason",
            "consecutive_failures", "retry_count",
        ]
        for field in required_fields:
            assert field in src, f"Missing field: {field}"

    def test_sources_health_status_values(self, db, client):
        src_active = _make_source(db, name="Active HS Test")
        src_degraded = _make_source(db, name="Degraded HS Test", consecutive_failures=2)
        src_disabled = _make_source(db, name="Disabled HS Test", is_active=False)
        db.commit()

        resp = client.get("/api/v1/admin/sources")
        sources_by_name = {s["name"]: s for s in resp.json()["sources"]}

        assert sources_by_name["Active HS Test"]["health_status"] == "active"
        assert sources_by_name["Degraded HS Test"]["health_status"] == "degraded"
        assert sources_by_name["Disabled HS Test"]["health_status"] == "disabled"


class TestM1CollectorOptimizationsAndHttpHandling:
    def test_collect_all_articles_streams_news_sources_once(self, db, monkeypatch):
        from app.services import collector

        stream_calls = 0
        original_collection = db.collection

        def wrapped_collection(name):
            col = original_collection(name)
            if name == "news_sources":
                orig_stream = col.stream

                def counted_stream():
                    nonlocal stream_calls
                    stream_calls += 1
                    return orig_stream()

                col.stream = counted_stream
            return col

        monkeypatch.setattr(db, "collection", wrapped_collection)
        monkeypatch.setattr(collector, "_fetch_feed", lambda _src: ([], None))

        collector.collect_all_articles(db)
        assert stream_calls == 1

    def test_seed_sources_auto_disables_deprecated_feeds(self, db):
        from app.services.collector import DEPRECATED_FEED_URLS, seed_sources_if_empty

        dep_url = next(iter(DEPRECATED_FEED_URLS))
        src = _make_source(db, name="Deprecated Feed", feed_url=dep_url, is_active=True)
        db.commit()

        seed_sources_if_empty(db)
        db.refresh(src)
        assert src.is_active is False
        assert "Deprecated" in (src.last_failure_reason or "")

    @pytest.mark.parametrize("status_code", [410, 404])
    def test_http_410_and_404_immediately_disable_source(self, db, status_code):
        from app.services import collector
        from app.services.monitoring import MAX_CONSECUTIVE_FAILURES

        src = _make_source(db, name=f"Dead {status_code}", feed_url=f"https://dead.test/{status_code}")
        db.commit()

        with patch.object(
            collector,
            "_fetch_feed",
            return_value=([], f"HTTP {status_code} fetching {src.feed_url}"),
        ):
            _, stats = collector.collect_all_articles(db)

        db.refresh(src)
        assert src.is_active is False
        assert src.consecutive_failures == MAX_CONSECUTIVE_FAILURES
        assert stats[src.name]["auto_disabled"] is True

    def test_http_403_extended_cooldown_and_fast_disable(self, db):
        from app.services import collector

        src = _make_source(db, name="Blocked 403", feed_url="https://blocked.test/rss")
        db.commit()

        with patch.object(
            collector,
            "_fetch_feed",
            return_value=([], f"HTTP 403 fetching {src.feed_url}"),
        ):
            collector.collect_all_articles(db)

        db.refresh(src)
        assert src.is_active is True
        assert src.consecutive_failures == 1
        # Even 6 hours later, 12h extended cooldown still skips fetch
        src.last_failure_at = datetime.now(timezone.utc) - timedelta(hours=6)
        assert collector._should_fetch(src) is False

        # Second 403 fast-tracks auto-disable
        src.last_failure_at = datetime.now(timezone.utc) - timedelta(hours=13)
        db.collection("news_sources").document(src.id).update({"last_failure_at": src.last_failure_at})
        with patch.object(
            collector,
            "_fetch_feed",
            return_value=([], f"HTTP 403 fetching {src.feed_url}"),
        ):
            _, stats = collector.collect_all_articles(db)

        db.refresh(src)
        assert src.is_active is False
        assert stats[src.name]["auto_disabled"] is True

    def test_fetch_feed_uses_compliant_user_agent_and_logs_403(self, monkeypatch, caplog):
        import httpx
        from app.services import collector

        captured_headers = {}

        from contextlib import contextmanager

        @contextmanager
        def fake_stream(method, url, timeout=15, follow_redirects=False, headers=None):
            captured_headers.update(headers or {})
            req = httpx.Request(method, url)
            resp = httpx.Response(403, request=req)
            yield resp

        monkeypatch.setattr(collector.httpx, "stream", fake_stream)
        src = NewsSource(
            id="s-403",
            name="Test403",
            domain="test403.com",
            feed_url="https://test403.com/rss",
        )
        articles, err = collector._fetch_feed(src)

        assert articles == []
        assert err is not None and err.startswith("HTTP 403")
        assert "SamayaPatrikaBot/2.0" in captured_headers.get("User-Agent", "")
        assert "[SOURCE BLOCKED]" in caplog.text

