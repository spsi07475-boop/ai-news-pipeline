"""
app/routers/admin.py
─────────────────────────────────────────────────────────────────────
Admin endpoints for monitoring pipeline health, source metrics, and scheduling.

Endpoints
─────────
GET  /api/v1/admin/dashboard               — pipeline metrics + source health
GET  /api/v1/admin/sources                 — all sources with full health info
POST /api/v1/admin/sources/{id}/enable     — re-enable a disabled source
POST /api/v1/admin/sources/{id}/disable    — manually disable a source
GET  /api/v1/admin/runs                    — recent pipeline runs
GET  /api/v1/admin/scheduler/status        — APScheduler job info
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import NewsSource, PipelineRun, RunStatus, SchedulerLog
from app.schemas import (
    DashboardResponse,
    NewsSourceResponse,
    PipelineMetrics,
    SourceHealthCounts,
    SourceHealthSummary,
)
from app.services.monitoring import get_source_health_counts, get_source_health_summary
from app.services.maintenance import get_database_health
from app.services.scheduler import get_scheduler_status

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Admin"])


# ─────────────────────────────────────────────────────────────────────
#  Dashboard
# ─────────────────────────────────────────────────────────────────────


@router.get("/dashboard", response_model=DashboardResponse)
def get_dashboard_metrics(db: Session = Depends(get_db)):
    """
    Returns high-level pipeline metrics together with source health statistics.
    """
    # ── Pipeline run metrics ───────────────────────────────────────
    total_runs = db.query(PipelineRun).count()
    successful_runs = (
        db.query(PipelineRun)
        .filter(PipelineRun.status == RunStatus.SUCCESS)
        .count()
    )
    failed_runs = (
        db.query(PipelineRun)
        .filter(PipelineRun.status == RunStatus.FAILED)
        .count()
    )
    partial_runs = (
        db.query(PipelineRun)
        .filter(PipelineRun.status == RunStatus.PARTIAL)
        .count()
    )

    success_rate = 0.0
    if total_runs > 0:
        success_rate = (successful_runs + partial_runs) / total_runs * 100

    avg_execution_time = 0.0
    runs_with_time = (
        db.query(PipelineRun)
        .filter(PipelineRun.execution_time_ms.isnot(None))
        .all()
    )
    if runs_with_time:
        avg_execution_time = (
            sum(r.execution_time_ms for r in runs_with_time) / len(runs_with_time)
        )

    metrics = PipelineMetrics(
        total_runs=total_runs,
        successful_runs=successful_runs,
        failed_runs=failed_runs,
        partial_runs=partial_runs,
        success_rate_percentage=round(success_rate, 2),
        avg_execution_time_ms=round(avg_execution_time, 2),
    )

    # ── Source health ──────────────────────────────────────────────
    health_counts = get_source_health_counts(db)
    source_summaries = [
        SourceHealthSummary(**s) for s in health_counts["sources"]
    ]
    source_health = SourceHealthCounts(
        total=health_counts["total"],
        active=health_counts["active"],
        degraded=health_counts["degraded"],
        disabled=health_counts["disabled"],
        sources=source_summaries,
    )

    return DashboardResponse(metrics=metrics, source_health=source_health)


# ─────────────────────────────────────────────────────────────────────
#  Sources
# ─────────────────────────────────────────────────────────────────────


@router.get("/sources")
def get_source_health(db: Session = Depends(get_db)):
    """
    Returns all NewsSource entries with full reliability health fields:
    last_success_at, last_failure_at, last_failure_reason, retry_count,
    consecutive_failures, health_status.
    """
    summary = get_source_health_summary(db)
    return {"sources": summary}


@router.post(
    "/sources/{source_id}/enable",
    summary="Re-enable a disabled source",
)
def enable_source(source_id: int, db: Session = Depends(get_db)):
    """
    Re-enable a source that was auto-disabled or manually disabled.
    Resets consecutive_failures to 0 so the backoff window is cleared.
    """
    source = db.get(NewsSource, source_id)
    if source is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Source {source_id} not found",
        )

    if source.is_active:
        return {
            "message": f"Source '{source.name}' is already active",
            "source_id": source_id,
            "health_status": source.health_status,
        }

    source.is_active = True
    source.consecutive_failures = 0
    source.last_failure_reason = None
    db.commit()
    db.refresh(source)

    logger.info(
        "[SOURCE ENABLED] %s (id=%d) re-enabled by admin. "
        "consecutive_failures reset to 0.",
        source.name,
        source.id,
    )

    return {
        "message": f"Source '{source.name}' has been re-enabled",
        "source_id": source_id,
        "health_status": source.health_status,
    }


@router.post(
    "/sources/{source_id}/disable",
    summary="Manually disable a source",
)
def disable_source(source_id: int, db: Session = Depends(get_db)):
    """
    Manually disable a source. The source will be skipped by the collector
    until re-enabled via the enable endpoint.
    """
    source = db.get(NewsSource, source_id)
    if source is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Source {source_id} not found",
        )

    if not source.is_active:
        return {
            "message": f"Source '{source.name}' is already disabled",
            "source_id": source_id,
            "health_status": source.health_status,
        }

    source.is_active = False
    db.commit()
    db.refresh(source)

    logger.info(
        "[SOURCE DISABLED] %s (id=%d) manually disabled by admin.",
        source.name,
        source.id,
    )

    return {
        "message": f"Source '{source.name}' has been disabled",
        "source_id": source_id,
        "health_status": source.health_status,
    }


# ─────────────────────────────────────────────────────────────────────
# ─────────────────────────────────────────────────────────────────────


# ─────────────────────────────────────────────────────────────────────
#  Scheduler
# ─────────────────────────────────────────────────────────────────────


@router.get("/scheduler/status")
def get_scheduler_info():
    """Returns the status of the APScheduler."""
    return get_scheduler_status()


@router.get("/scheduler/logs")
def get_scheduler_logs(
    limit: int = 20,
    db: Session = Depends(get_db),
):
    """Return recent persistent scheduler events."""
    rows = db.query(SchedulerLog).order_by(SchedulerLog.id.desc()).limit(limit).all()
    return {
        "logs": [
            {
                "id": row.id,
                "job_id": row.job_id,
                "status": row.status,
                "message": row.message,
                "scheduled_at": row.scheduled_at,
                "created_at": row.created_at,
            }
            for row in rows
        ]
    }


@router.get("/database/health")
def database_health(db: Session = Depends(get_db)):
    """Return database health and high-level storage counters."""
    return get_database_health(db)
