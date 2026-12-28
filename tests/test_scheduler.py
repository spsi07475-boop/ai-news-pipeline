import pytest
from datetime import datetime, timedelta, timezone

from app.models import RunStatus
from app.services.scheduler import (
    _job_catchup_due,
    _pipeline_catchup_due,
    _recover_stale_pipeline_runs,
    get_scheduler_status,
    scheduler,
    shutdown_scheduler,
    start_scheduler,
)

@pytest.mark.asyncio
async def test_scheduler_starts_and_stops():
    # Ensure it's stopped initially (or stop it if tests run in parallel)
    if scheduler.running:
        shutdown_scheduler()
    
    assert not scheduler.running
    
    start_scheduler()
    assert scheduler.running
    
    status = get_scheduler_status()
    assert status["running"] is True
    assert len(status["jobs"]) >= 1
    
    job = scheduler.get_job("news_pipeline")
    assert job is not None
    assert job.max_instances == 1
    assert job.coalesce is True
    
    shutdown_scheduler()


def test_recover_stale_pipeline_runs_marks_old_running_runs_failed(db, monkeypatch):
    monkeypatch.setattr("app.services.scheduler.settings.collection_interval_minutes", 30)
    monkeypatch.setattr("app.services.scheduler._log_scheduler_event", lambda *args, **kwargs: None)

    now = datetime.now(timezone.utc)
    stale_started_at = now - timedelta(hours=3)
    recent_started_at = now - timedelta(minutes=10)

    db.collection("pipeline_runs").document("stale-run").set({
        "status": RunStatus.RUNNING.value,
        "started_at": stale_started_at,
        "finished_at": None,
    })
    db.collection("pipeline_runs").document("recent-run").set({
        "status": RunStatus.RUNNING.value,
        "started_at": recent_started_at,
        "finished_at": None,
    })

    recovered = _recover_stale_pipeline_runs(db)

    stale = db.collection("pipeline_runs").document("stale-run").get().to_dict()
    recent = db.collection("pipeline_runs").document("recent-run").get().to_dict()

    assert recovered == 1
    assert stale["status"] == RunStatus.FAILED.value
    assert stale["finished_at"] is not None
    assert "service restarted" in stale["error_message"]
    assert recent["status"] == RunStatus.RUNNING.value
    assert recent["finished_at"] is None


def test_pipeline_catchup_due_when_last_success_is_old(db, monkeypatch):
    monkeypatch.setattr("app.services.scheduler.settings.collection_interval_minutes", 30)

    db.collection("pipeline_runs").document("old-success").set({
        "status": RunStatus.SUCCESS.value,
        "started_at": datetime.now(timezone.utc) - timedelta(hours=2),
        "finished_at": datetime.now(timezone.utc) - timedelta(hours=2),
    })

    assert _pipeline_catchup_due(db) is True


def test_pipeline_catchup_not_due_when_recent_run_exists(db, monkeypatch):
    monkeypatch.setattr("app.services.scheduler.settings.collection_interval_minutes", 30)

    db.collection("pipeline_runs").document("recent-success").set({
        "status": RunStatus.SUCCESS.value,
        "started_at": datetime.now(timezone.utc) - timedelta(minutes=5),
        "finished_at": datetime.now(timezone.utc) - timedelta(minutes=5),
    })

    assert _pipeline_catchup_due(db) is False


def test_job_catchup_uses_watermark_even_when_scheduler_logs_flooded(db):
    now = datetime.now(timezone.utc)
    # Simulate 60 recent pipeline logs pushing daily job logs out of top-50 window
    for i in range(60):
        db.collection("scheduler_logs").document(f"pipe-{i}").set({
            "job_id": "news_pipeline",
            "status": "success",
            "created_at": now - timedelta(minutes=i * 5),
        })
    db.collection("system_state").document("job_database_backup").set({
        "job_id": "database_backup",
        "last_status": "success",
        "last_success_at": now - timedelta(hours=10),
        "last_attempt_at": now - timedelta(hours=10),
    })

    assert _job_catchup_due(db, "database_backup", timedelta(hours=24)) is False


def test_job_catchup_respects_failed_cooldown(db):
    now = datetime.now(timezone.utc)
    db.collection("system_state").document("job_database_cleanup").set({
        "job_id": "database_cleanup",
        "last_status": "failed",
        "last_success_at": now - timedelta(hours=30),
        "last_attempt_at": now - timedelta(hours=1),
    })

    assert _job_catchup_due(db, "database_cleanup", timedelta(hours=24)) is False


def test_job_catchup_due_when_watermark_older_than_24h(db):
    now = datetime.now(timezone.utc)
    db.collection("system_state").document("job_database_backup").set({
        "job_id": "database_backup",
        "last_status": "success",
        "last_success_at": now - timedelta(hours=25),
        "last_attempt_at": now - timedelta(hours=25),
    })

    assert _job_catchup_due(db, "database_backup", timedelta(hours=24)) is True


def test_batch_check_seen_articles_caches_confirmed_keys(db):
    from app.services.dedup import article_dedup_key, batch_check_seen_articles, clear_seen_keys_cache

    clear_seen_keys_cache()
    raw = {"source_id": "s1", "original_url": "https://example.com/cached-story", "raw_title": "Cached"}
    key = article_dedup_key(raw)
    db.collection("news_articles").document("art-1").set({
        "dedup_key": key,
        "url_hash": key,
    })

    first = batch_check_seen_articles(db, [raw])
    assert key in first

    # Remove from mock DB — memory cache must still return it without needing another read
    db.collection("news_articles").document("art-1").delete()
    second = batch_check_seen_articles(db, [raw])
    assert key in second
    clear_seen_keys_cache()


def test_recover_stale_pipeline_runs_limits_query_to_50(monkeypatch):
    captured = {}

    class QueryStub:
        def limit(self, n):
            captured["limit"] = n
            return self

        def stream(self, timeout=None):
            return []

    class CollectionStub:
        def where(self, *args, **kwargs):
            return QueryStub()

    class DbStub:
        def collection(self, name):
            captured["collection"] = name
            return CollectionStub()

    assert _recover_stale_pipeline_runs(DbStub()) == 0
    assert captured == {"collection": "pipeline_runs", "limit": 50}


def test_scheduler_quota_pause_blocks_listener_writes_and_ping_db(db, monkeypatch):
    from types import SimpleNamespace
    from google.api_core.exceptions import ResourceExhausted
    from app.services import scheduler as sched_mod

    sched_mod.clear_firestore_quota_pause()
    monkeypatch.setattr(sched_mod, "get_firestore_client", lambda: db)
    monkeypatch.setattr(sched_mod.settings, "github_backup_repo", "owner/repo")
    monkeypatch.setattr(sched_mod.settings, "github_backup_token", "token")

    ping_calls = {"count": 0}
    monkeypatch.setattr(sched_mod, "ping_db", lambda: ping_calls.__setitem__("count", ping_calls["count"] + 1) or True)

    watermark_calls = {"count": 0}
    monkeypatch.setattr(
        sched_mod,
        "_record_job_watermark",
        lambda *args, **kwargs: watermark_calls.__setitem__("count", watermark_calls["count"] + 1),
    )

    monkeypatch.setattr(
        sched_mod,
        "backup_firestore_to_github",
        lambda: (_ for _ in ()).throw(ResourceExhausted("429 Quota exceeded")),
    )

    with pytest.raises(ResourceExhausted):
        sched_mod._scheduled_backup()

    # Watermark write and failed scheduler_logs write must have been skipped
    assert watermark_calls["count"] == 0
    logs = list(db.collection("scheduler_logs").stream())
    assert [d.to_dict().get("status") for d in logs] == ["started"]
    assert sched_mod._is_firestore_quota_paused() is True

    # Simulate APScheduler listener firing on EVENT_JOB_ERROR: must NOT write to Firestore
    sched_mod._scheduler_listener(
        SimpleNamespace(
            job_id="database_backup",
            exception=ResourceExhausted("429 Quota exceeded"),
            scheduled_run_time=None,
            code=0,
        )
    )
    assert len(list(db.collection("scheduler_logs").stream())) == 1

    # Subsequent job readiness checks must skip ping_db while quota pause is active
    ping_before = ping_calls["count"]
    assert sched_mod._database_ready_for_job("news_pipeline") is False
    assert ping_calls["count"] == ping_before

    sched_mod.clear_firestore_quota_pause()
