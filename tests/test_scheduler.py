import pytest
from datetime import datetime, timedelta, timezone

from app.models import RunStatus
from app.services.scheduler import (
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
