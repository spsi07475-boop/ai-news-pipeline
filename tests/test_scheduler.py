import pytest
from unittest.mock import patch, MagicMock
from app.services.scheduler import start_scheduler, shutdown_scheduler, get_scheduler_status, scheduler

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
