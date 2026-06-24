"""
app/routers/admin.py
─────────────────────────────────────────────────────────────────────
Admin endpoints for monitoring pipeline health, source metrics, and scheduling using Firestore.
"""

import logging
import httpx
import base64
import json

from fastapi import APIRouter, Depends, HTTPException, status
from google.cloud import firestore
from app.config import settings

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
from app.security import require_admin_api_key
from app.services.firestore_utils import model_from_doc

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Admin"], dependencies=[Depends(require_admin_api_key)])


@router.get("/dashboard", response_model=DashboardResponse)
def get_dashboard_metrics(db: firestore.Client = Depends(get_db)):
    total_runs = 0
    successful_runs = 0
    failed_runs = 0
    partial_runs = 0
    runs_with_time = []

    try:
        docs = list(db.collection("pipeline_runs").stream())
        total_runs = len(docs)
        for doc in docs:
            run = model_from_doc(PipelineRun, doc)
            if run.status == RunStatus.SUCCESS.value:
                successful_runs += 1
            elif run.status == RunStatus.FAILED.value:
                failed_runs += 1
            elif run.status == RunStatus.PARTIAL.value:
                partial_runs += 1
                
            if run.execution_time_ms is not None:
                runs_with_time.append(run.execution_time_ms)
    except Exception as e:
        logger.error(f"Error getting dashboard metrics: {e}")

    success_rate = 0.0
    if total_runs > 0:
        success_rate = (successful_runs + partial_runs) / total_runs * 100

    avg_execution_time = 0.0
    if runs_with_time:
        avg_execution_time = sum(runs_with_time) / len(runs_with_time)

    metrics = PipelineMetrics(
        total_runs=total_runs,
        successful_runs=successful_runs,
        failed_runs=failed_runs,
        partial_runs=partial_runs,
        success_rate_percentage=round(success_rate, 2),
        avg_execution_time_ms=round(avg_execution_time, 2),
    )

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


@router.get("/sources")
def get_source_health(db: firestore.Client = Depends(get_db)):
    summary = get_source_health_summary(db)
    return {"sources": summary}


@router.post(
    "/sources/{source_id}/enable",
    summary="Re-enable a disabled source",
)
def enable_source(source_id: str, db: firestore.Client = Depends(get_db)):
    doc_ref = db.collection("news_sources").document(source_id)
    doc = doc_ref.get()
    
    if not doc.exists:  # type: ignore[union-attr]
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Source {source_id} not found",
        )

    source = model_from_doc(NewsSource, doc)

    if source.is_active:
        return {
            "message": f"Source '{source.name}' is already active",
            "source_id": source_id,
            "health_status": source.health_status,
        }

    source.is_active = True
    source.consecutive_failures = 0
    source.last_failure_reason = None
    
    doc_ref.update({
        "is_active": True,
        "consecutive_failures": 0,
        "last_failure_reason": None
    })

    logger.info(
        "[SOURCE ENABLED] %s (id=%s) re-enabled by admin. "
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
def disable_source(source_id: str, db: firestore.Client = Depends(get_db)):
    doc_ref = db.collection("news_sources").document(source_id)
    doc = doc_ref.get()
    
    if not doc.exists:  # type: ignore[union-attr]
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Source {source_id} not found",
        )

    source = model_from_doc(NewsSource, doc)

    if not source.is_active:
        return {
            "message": f"Source '{source.name}' is already disabled",
            "source_id": source_id,
            "health_status": source.health_status,
        }

    source.is_active = False
    doc_ref.update({"is_active": False})

    logger.info(
        "[SOURCE DISABLED] %s (id=%s) manually disabled by admin.",
        source.name,
        source.id,
    )

    return {
        "message": f"Source '{source.name}' has been disabled",
        "source_id": source_id,
        "health_status": source.health_status,
    }


@router.get("/scheduler/status")
def get_scheduler_info():
    return get_scheduler_status()


@router.get("/scheduler/logs")
def get_scheduler_logs(
    limit: int = 20,
    db: firestore.Client = Depends(get_db),
):
    docs = list(db.collection("scheduler_logs").order_by("created_at", direction=firestore.Query.DESCENDING).limit(limit).stream())
    logs = []
    for doc in docs:
        data = doc.to_dict() or {}
        logs.append({
            "id": doc.id,
            "job_id": data.get("job_id"),
            "status": data.get("status"),
            "message": data.get("message"),
            "scheduled_at": data.get("scheduled_at"),
            "created_at": data.get("created_at"),
        })
    return {"logs": logs}


@router.get("/database/health")
def database_health(db: firestore.Client = Depends(get_db)):
    return get_database_health(db)


@router.get("/backups")
def list_backups():
    if not settings.github_backup_repo or not settings.github_backup_token:
        raise HTTPException(status_code=500, detail="GitHub backup settings not configured.")
        
    url = f"https://api.github.com/repos/{settings.github_backup_repo}/contents/backups"
    headers = {
        "Authorization": f"Bearer {settings.github_backup_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }
    
    resp = httpx.get(url, headers=headers)
    if resp.status_code == 404:
        return {"backups": []}
    
    if resp.status_code != 200:
        raise HTTPException(status_code=resp.status_code, detail=f"Failed to fetch backups from GitHub: {resp.text}")
        
    data = resp.json()
    if not isinstance(data, list):
        data = [data]
        
    backups = []
    for item in data:
        if item.get("type") == "file" and item.get("name").endswith(".json"):
            backups.append({
                "name": item.get("name"),
                "size": item.get("size"),
                "download_url": item.get("download_url"),
                "html_url": item.get("html_url")
            })
            
    return {"backups": sorted(backups, key=lambda x: x["name"], reverse=True)}


@router.get("/backups/{filename}")
def get_backup(filename: str):
    if not settings.github_backup_repo or not settings.github_backup_token:
        raise HTTPException(status_code=500, detail="GitHub backup settings not configured.")
        
    url = f"https://api.github.com/repos/{settings.github_backup_repo}/contents/backups/{filename}"
    headers = {
        "Authorization": f"Bearer {settings.github_backup_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }
    
    resp = httpx.get(url, headers=headers)
    if resp.status_code == 404:
        raise HTTPException(status_code=404, detail="Backup not found")
        
    if resp.status_code != 200:
        raise HTTPException(status_code=resp.status_code, detail=f"Failed to fetch backup from GitHub: {resp.text}")
        
    data = resp.json()
    content_b64 = data.get("content", "")
    try:
        content = base64.b64decode(content_b64).decode('utf-8')
        return json.loads(content)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to decode backup content: {e}")
