"""
app/routers/admin.py
─────────────────────────────────────────────────────────────────────
Admin endpoints for monitoring pipeline health, source metrics, and scheduling using Firestore.
"""

import gzip
import hashlib
import io
import json
import logging
import re
import threading
import time
import uuid
from datetime import datetime, timezone, timedelta
from typing import Optional, List
from urllib.parse import urlparse
from zoneinfo import ZoneInfo
import base64
import httpx
from pydantic import BaseModel, Field, field_validator

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from google.cloud import firestore
from app.config import settings

from app.database import get_db
from app.models import ArticleStatus
from app.models import NewsSource, PipelineRun, RunStatus, SchedulerLog
from app.schemas import (
    DashboardResponse,
    NewsSourceResponse,
    PipelineMetrics,
    SourceHealthCounts,
    SourceHealthSummary,
)
from app.services.audit import log_admin_action
from app.services.monitoring import get_source_health_counts, get_source_health_summary
from app.services.maintenance import archive_old_published_articles, get_database_health, live_news_cutoff
from app.services.scheduler import get_scheduler_status
from app.security import get_current_admin, require_admin_api_key, require_admin_role, require_primary_admin
from app.services.firestore_utils import model_from_doc
from app.services.public_cache import clear_public_news_cache, get_public_cache
from app.services.collector import DEFAULT_FEEDS, _fetch_feed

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
        docs = list(
            db.collection("pipeline_runs")
            .order_by("started_at", direction=firestore.Query.DESCENDING)
            .limit(50)
            .stream()
        )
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
    dependencies=[Depends(require_admin_role)],
)
def enable_source(
    source_id: str,
    current_admin: dict = Depends(get_current_admin),
    db: firestore.Client = Depends(get_db),
):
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
    log_admin_action(
        db,
        actor=str(current_admin.get("username") or "admin"),
        action="source.enable",
        target_type="source",
        target_id=source_id,
        target_title=source.name,
    )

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
    dependencies=[Depends(require_admin_role)],
)
def disable_source(
    source_id: str,
    current_admin: dict = Depends(get_current_admin),
    db: firestore.Client = Depends(get_db),
):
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
    log_admin_action(
        db,
        actor=str(current_admin.get("username") or "admin"),
        action="source.disable",
        target_type="source",
        target_id=source_id,
        target_title=source.name,
    )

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
    limit: int = Query(default=20, ge=1, le=200),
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


_BACKUP_FILENAME_RE = re.compile(r"^firestore_backup_\d{8}_\d{6}\.json(\.gz)?$")
_MAX_BACKUP_DECOMPRESSED_BYTES = 20 * 1024 * 1024
_SAFE_DOC_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def _safe_gzip_decompress(raw_bytes: bytes, max_bytes: int = _MAX_BACKUP_DECOMPRESSED_BYTES) -> bytes:
    with gzip.GzipFile(fileobj=io.BytesIO(raw_bytes)) as gz:
        out = bytearray()
        while True:
            chunk = gz.read(64 * 1024)
            if not chunk:
                break
            out.extend(chunk)
            if len(out) > max_bytes:
                raise ValueError("Decompressed backup exceeds maximum allowed size.")
        return bytes(out)


def _is_trusted_github_api_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    return parsed.scheme == "https" and (parsed.hostname or "").lower() == "api.github.com"


@router.get("/backups", dependencies=[Depends(require_primary_admin)])
def list_backups():
    if not settings.github_backup_repo or not settings.github_backup_token:
        raise HTTPException(status_code=500, detail="GitHub backup settings not configured.")
        
    url = f"https://api.github.com/repos/{settings.github_backup_repo}/contents/backups"
    headers = {
        "Authorization": f"Bearer {settings.github_backup_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }
    
    resp = httpx.get(url, headers=headers, timeout=10.0)
    if resp.status_code == 404:
        return {"backups": []}
    
    if resp.status_code != 200:
        logger.warning("Failed to fetch backups from GitHub: HTTP %s", resp.status_code)
        raise HTTPException(status_code=502, detail="Failed to fetch backups from GitHub.")
        
    data = resp.json()
    if not isinstance(data, list):
        data = [data]
        
    backups = []
    for item in data:
        name = str(item.get("name") or "")
        if item.get("type") == "file" and (name.endswith(".json") or name.endswith(".json.gz")):
            backups.append({
                "name": name,
                "size": item.get("size"),
                "download_url": item.get("download_url"),
                "html_url": item.get("html_url")
            })
            
    return {"backups": sorted(backups, key=lambda x: x["name"], reverse=True)}


@router.get("/archives")
def list_news_archives():
    """List dedicated older-news archives without downloading their contents."""
    if not settings.github_backup_repo or not settings.github_backup_token:
        return {
            "configured": False,
            "cutoff": live_news_cutoff().isoformat(),
            "archives": [],
        }
    url = f"https://api.github.com/repos/{settings.github_backup_repo}/contents/archives"
    headers = {
        "Authorization": f"Bearer {settings.github_backup_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    response = httpx.get(url, headers=headers, timeout=10.0)
    if response.status_code == 404:
        items = []
    elif response.status_code == 200:
        items = response.json()
    else:
        raise HTTPException(response.status_code, detail="Unable to load GitHub news archives.")
    archives = [
        {
            "name": item.get("name"),
            "size": item.get("size", 0),
            "html_url": item.get("html_url"),
        }
        for item in (items if isinstance(items, list) else [])
        if item.get("type") == "file" and item.get("name", "").endswith(".json")
    ]
    return {
        "configured": True,
        "cutoff": live_news_cutoff().isoformat(),
        "archives": sorted(archives, key=lambda item: item["name"], reverse=True),
    }


@router.post("/archives/run", dependencies=[Depends(require_primary_admin)])
def run_news_archive(
    current_admin: dict = Depends(get_current_admin),
    db: firestore.Client = Depends(get_db),
):
    """Archive older published news now; deletion only follows a successful upload."""
    try:
        result = archive_old_published_articles(db)
        log_admin_action(
            db,
            actor=str(current_admin.get("username") or "admin"),
            action="archive.run",
            target_type="archive",
            details={"deleted": result.get("deleted", 0)} if isinstance(result, dict) else {},
        )
        return result
    except Exception as exc:
        logger.error("Manual news archive failed: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Archive could not be verified, so no older news was deleted.",
        ) from exc


@router.post("/backups/run", dependencies=[Depends(require_primary_admin)])
def run_manual_backup(
    current_admin: dict = Depends(get_current_admin),
    db: firestore.Client = Depends(get_db),
):
    """Trigger a bounded Firestore backup to GitHub now and return the uploaded URL."""
    if not settings.github_backup_repo or not settings.github_backup_token:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="GitHub backup settings not configured.",
        )
    try:
        from app.services.backup import backup_firestore_to_github

        url = backup_firestore_to_github()
        if not url:
            raise RuntimeError("Backup did not return an uploaded URL.")
        log_admin_action(
            db,
            actor=str(current_admin.get("username") or "admin"),
            action="backup.run",
            target_type="backup",
            details={"url": url},
        )
        return {"status": "ok", "backup_url": url}
    except Exception as exc:
        logger.error("Manual backup failed: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Manual backup failed. Check server logs for details.",
        ) from exc


@router.get("/backups/{filename}", dependencies=[Depends(require_primary_admin)])
def get_backup(filename: str):
    if not _BACKUP_FILENAME_RE.fullmatch(filename):
        raise HTTPException(status_code=400, detail="Invalid backup filename.")
    if not settings.github_backup_repo or not settings.github_backup_token:
        raise HTTPException(status_code=500, detail="GitHub backup settings not configured.")
        
    url = f"https://api.github.com/repos/{settings.github_backup_repo}/contents/backups/{filename}"
    headers = {
        "Authorization": f"Bearer {settings.github_backup_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }
    
    resp = httpx.get(url, headers=headers, timeout=10.0)
    if resp.status_code == 404:
        raise HTTPException(status_code=404, detail="Backup not found")
        
    if resp.status_code != 200:
        logger.warning("Failed to fetch backup %s from GitHub: HTTP %s", filename, resp.status_code)
        raise HTTPException(status_code=502, detail="Failed to fetch backup from GitHub.")
        
    data = resp.json()
    content_b64 = data.get("content", "")
    try:
        raw_bytes = base64.b64decode(content_b64)
        if filename.endswith(".gz"):
            raw_bytes = _safe_gzip_decompress(raw_bytes)
        content = raw_bytes.decode("utf-8")
        return json.loads(content)
    except ValueError:
        raise HTTPException(status_code=413, detail="Backup exceeds maximum allowed decompressed size.")
    except Exception:
        logger.exception("Failed to decode backup %s", filename)
        raise HTTPException(status_code=500, detail="Failed to decode backup content.")


# ── Manual News CRUD & Notifications ─────────────────────────────────────────

def generate_unique_slug(db: firestore.Client, title: str) -> str:
    # Basic slugification
    base_slug = re.sub(r'[\s_-]+', '-', re.sub(r'[^\w\s-]', '', title.lower().strip()))
    if not base_slug:
        base_slug = "news-article"
    slug = base_slug
    counter = 1
    while True:
        docs = list(db.collection("news_articles").where(filter=firestore.FieldFilter("slug", "==", slug)).limit(1).stream())
        if not docs:
            return slug
        slug = f"{base_slug}-{counter}"
        counter += 1


def _serialize_article_doc(doc_id: str, data: dict) -> dict:
    out = dict(data or {})
    for k, v in list(out.items()):
        if isinstance(v, datetime):
            out[k] = v.isoformat()
    out["id"] = doc_id
    return out


def _validate_optional_http_url(url: str | None, field_name: str) -> str:
    cleaned = (url or "").strip()
    if not cleaned:
        return ""
    if not re.match(r"^https?://", cleaned, flags=re.IGNORECASE):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"{field_name} must start with http:// or https://",
        )
    return cleaned


def _contains_kannada(text: str) -> bool:
    return bool(re.search(r"[\u0C80-\u0CFF]", text or ""))


def _article_display_title(data: dict) -> str:
    return str(
        data.get("title_en")
        or data.get("title_kn")
        or data.get("raw_title")
        or "Untitled"
    )


def send_fcm_notification(
    db: firestore.Client,
    *,
    title: str,
    body: str,
    article_id: Optional[str] = None,
    article_slug: Optional[str] = None,
) -> dict:
    try:
        from firebase_admin import messaging
    except ImportError:
        logger.warning("firebase_admin.messaging could not be imported. Skipping notification.")
        return {"sent": False, "token_count": 0, "success_count": 0, "failure_count": 0, "warning": "Firebase messaging SDK unavailable."}

    try:
        docs = list(db.collection("device_tokens").stream())
        tokens = [doc.to_dict().get("token") for doc in docs if doc.to_dict() and doc.to_dict().get("token")]

        if not tokens:
            logger.info("No registered device tokens found. Skipping FCM notification.")
            return {"sent": False, "token_count": 0, "success_count": 0, "failure_count": 0, "warning": "No registered device tokens found."}

        resolved_slug = str(article_slug or article_id or "")
        if article_id and not article_slug:
            article_doc = db.collection("news_articles").document(str(article_id)).get()
            if article_doc.exists:
                resolved_slug = str((article_doc.to_dict() or {}).get("slug") or article_id)

        data_payload: dict[str, str] = {}
        if article_id:
            data_payload["articleId"] = str(article_id)
        if resolved_slug:
            data_payload["articleSlug"] = resolved_slug

        success_count = 0
        failure_count = 0
        batch_size = 500
        for i in range(0, len(tokens), batch_size):
            chunk = tokens[i : i + batch_size]
            message = messaging.MulticastMessage(
                notification=messaging.Notification(
                    title=title,
                    body=body,
                ),
                android=messaging.AndroidConfig(
                    priority="high",
                    notification=messaging.AndroidNotification(
                        channel_id="breaking-news",
                        icon="ic_stat_notification",
                        color="#B22B1D",
                        sound="default",
                        visibility="public",
                    ),
                ),
                data=data_payload,
                tokens=chunk,
            )
            send_fn = getattr(messaging, "send_each_for_multicast", None) or getattr(messaging, "send_multicast")
            response = send_fn(message)
            success_count += int(getattr(response, "success_count", 0))
            failure_count += int(getattr(response, "failure_count", 0))
            # Prune unregistered/invalid tokens returned by FCM.
            responses = getattr(response, "responses", None) or []
            for idx, send_resp in enumerate(responses):
                if getattr(send_resp, "success", True) or idx >= len(chunk):
                    continue
                err = getattr(send_resp, "exception", None)
                err_name = err.__class__.__name__ if err is not None else ""
                if err_name in ("UnregisteredError", "SenderIdMismatchError"):
                    try:
                        token_id = hashlib.sha256(chunk[idx].encode("utf-8")).hexdigest()
                        db.collection("device_tokens").document(token_id).delete()
                    except Exception:
                        pass
            logger.info("FCM batch sent: %s success, %s failure", response.success_count, response.failure_count)

        return {
            "sent": True,
            "token_count": len(tokens),
            "success_count": success_count,
            "failure_count": failure_count,
        }
    except Exception:
        logger.exception("Failed to send FCM notification.")
        return {"sent": False, "token_count": 0, "success_count": 0, "failure_count": 0, "warning": "Notification delivery failed."}


def send_breaking_notification(db: firestore.Client, title: str, article_id: str) -> dict:
    return send_fcm_notification(
        db,
        title="Samaya Patrika • Breaking News",
        body=title,
        article_id=article_id,
    )


class AdminArticlePayload(BaseModel):
    title: str = Field(default="", max_length=300)
    summary: Optional[str] = Field(default="", max_length=1000)
    content: Optional[str] = Field(default="", max_length=50_000)
    title_en: Optional[str] = Field(default=None, max_length=300)
    summary_en: Optional[str] = Field(default=None, max_length=1000)
    content_en: Optional[str] = Field(default=None, max_length=50_000)
    title_kn: Optional[str] = Field(default=None, max_length=300)
    summary_kn: Optional[str] = Field(default=None, max_length=1000)
    content_kn: Optional[str] = Field(default=None, max_length=50_000)
    category: Optional[str] = Field(default="General", max_length=100)
    image_url: Optional[str] = Field(default="", max_length=2000)
    source_name: Optional[str] = Field(default="Self", max_length=200)
    source_url: Optional[str] = Field(default="", max_length=2000)
    is_breaking: bool = False
    is_pinned: Optional[bool] = None
    pinned_until: Optional[datetime] = None
    priority: Optional[int] = Field(default=None, ge=1, le=5)
    status: Optional[str] = Field(default="published", pattern="^(draft|published)$")
    send_notification: bool = False
    tags: List[str] = Field(default_factory=list, max_length=30)

    @field_validator("tags")
    @classmethod
    def validate_tag_lengths(cls, value: List[str]) -> List[str]:
        cleaned: List[str] = []
        for tag in value:
            if not isinstance(tag, str):
                continue
            item = tag.strip()
            if len(item) > 50:
                raise ValueError("Each tag must be at most 50 characters.")
            if item:
                cleaned.append(item)
        return cleaned


def _build_bilingual_article_fields(payload: AdminArticlePayload) -> dict:
    raw_title_input = (payload.title or "").strip()
    raw_summary_input = (payload.summary or "").strip()
    raw_content_input = (payload.content or "").strip()

    t_en = payload.title_en.strip() if payload.title_en is not None else ""
    s_en = payload.summary_en.strip() if payload.summary_en is not None else ""
    c_en = payload.content_en.strip() if payload.content_en is not None else ""

    t_kn = payload.title_kn.strip() if payload.title_kn is not None else ""
    s_kn = payload.summary_kn.strip() if payload.summary_kn is not None else ""
    c_kn = payload.content_kn.strip() if payload.content_kn is not None else ""

    has_explicit_bilingual = any(
        val is not None
        for val in (
            payload.title_en,
            payload.summary_en,
            payload.content_en,
            payload.title_kn,
            payload.summary_kn,
            payload.content_kn,
        )
    )

    if has_explicit_bilingual:
        # Fill missing side gracefully if base fields were also supplied.
        if not t_en and raw_title_input and not _contains_kannada(raw_title_input):
            t_en = raw_title_input
        if not s_en and raw_summary_input and not _contains_kannada(raw_summary_input):
            s_en = raw_summary_input
        if not c_en and raw_content_input and not _contains_kannada(raw_content_input):
            c_en = raw_content_input
        if not t_kn and raw_title_input and _contains_kannada(raw_title_input):
            t_kn = raw_title_input
        if not s_kn and raw_summary_input and _contains_kannada(raw_summary_input):
            s_kn = raw_summary_input
        if not c_kn and raw_content_input and _contains_kannada(raw_content_input):
            c_kn = raw_content_input
    else:
        if _contains_kannada(f"{raw_title_input} {raw_summary_input} {raw_content_input}"):
            t_kn, s_kn, c_kn = raw_title_input, raw_summary_input, raw_content_input
        else:
            t_en, s_en, c_en = raw_title_input, raw_summary_input, raw_content_input

    primary_title = t_en or t_kn or raw_title_input
    if len(primary_title) < 3:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Provide a title of at least 3 characters in English or Kannada.",
        )

    primary_content = c_en or c_kn or raw_content_input
    primary_summary = s_en or s_kn or raw_summary_input
    original_language = "kn" if (t_kn and not t_en) else "en"

    return {
        "raw_title": t_kn if original_language == "kn" else primary_title,
        "raw_content": c_kn if original_language == "kn" else primary_content,
        "summary": s_en or s_kn or primary_summary,
        "title_en": t_en or None,
        "summary_en": s_en or None,
        "content_en": c_en or None,
        "title_kn": t_kn or None,
        "summary_kn": s_kn or None,
        "content_kn": c_kn or None,
        "original_language": original_language,
        "_slug_source": t_en or t_kn or primary_title,
    }


def _resolve_priority_and_pin(
    *,
    is_pinned: Optional[bool],
    priority: Optional[int],
    is_breaking: bool,
    existing_pinned: bool = False,
    existing_priority: int = 4,
) -> tuple[bool, int]:
    pinned = existing_pinned if is_pinned is None else bool(is_pinned)
    if pinned:
        return True, 1
    if priority is not None:
        return int(priority) == 1, int(priority)
    if is_breaking:
        return False, min(existing_priority, 2) if existing_priority else 2
    if is_pinned is False and existing_pinned:
        return False, 4
    return False, existing_priority or 4


@router.post("/articles")
def create_article(
    payload: AdminArticlePayload,
    current_admin: dict = Depends(get_current_admin),
    db: firestore.Client = Depends(get_db),
):
    try:
        image_url = _validate_optional_http_url(payload.image_url, "Image URL")
        source_url = _validate_optional_http_url(payload.source_url, "Source URL")
        bilingual = _build_bilingual_article_fields(payload)
        slug_source = bilingual.pop("_slug_source")

        # Ensure default manual source exists
        source_ref = db.collection("news_sources").document("admin")
        if not source_ref.get().exists:
            source_ref.set({
                "id": "admin",
                "name": "Samaya Patrika Desk",
                "domain": "samayapatrika.app",
                "feed_url": "",
                "is_active": True,
                "consecutive_failures": 0,
            })

        slug = generate_unique_slug(db, slug_source)
        url_hash = hashlib.sha256(slug.encode("utf-8")).hexdigest()
        article_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)
        target_status = payload.status if payload.status in (ArticleStatus.DRAFT.value, ArticleStatus.PUBLISHED.value) else ArticleStatus.PUBLISHED.value
        is_pinned, priority = _resolve_priority_and_pin(
            is_pinned=payload.is_pinned,
            priority=payload.priority,
            is_breaking=payload.is_breaking,
            existing_pinned=False,
            existing_priority=4,
        )
        actor = str(current_admin.get("username") or "Administrator")
        source_name = (payload.source_name or "Self").strip() or "Self"

        article_data = {
            "id": article_id,
            "source_id": "admin",
            "source_name": source_name,
            "source_url": source_url or f"https://samayapatrika.app/article/{slug}",
            "url_hash": url_hash,
            "dedup_key": url_hash,
            "original_url": source_url or f"https://samayapatrika.app/article/{slug}",
            **bilingual,
            "category": payload.category or "General",
            "tags": [t.strip() for t in payload.tags if t and t.strip()],
            "image_url": image_url,
            "author": actor,
            "is_breaking": payload.is_breaking,
            "is_pinned": is_pinned,
            "pinned_until": payload.pinned_until if is_pinned else None,
            "status": target_status,
            "slug": slug,
            "quality_score": 10.0,
            "priority": priority,
            "created_at": now,
            "updated_at": now,
            "published_at": now if target_status == ArticleStatus.PUBLISHED.value else None,
        }

        db.collection("news_articles").document(article_id).set(article_data)
        if target_status == ArticleStatus.PUBLISHED.value:
            clear_public_news_cache()

        notification_result = None
        if target_status == ArticleStatus.PUBLISHED.value and payload.send_notification:
            notification_result = send_breaking_notification(db, _article_display_title(article_data), article_id)

        log_admin_action(
            db,
            actor=actor,
            action="article.publish" if target_status == ArticleStatus.PUBLISHED.value else "article.create",
            target_type="article",
            target_id=article_id,
            target_title=_article_display_title(article_data),
            details={
                "status": target_status,
                "category": article_data["category"],
                "is_breaking": payload.is_breaking,
                "is_pinned": is_pinned,
                "notification_sent": bool(notification_result and notification_result.get("sent")),
            },
        )

        serialized = _serialize_article_doc(article_id, article_data)
        if notification_result is not None:
            serialized["notification"] = notification_result
        return serialized
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error creating manual article: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create article."
        )


@router.put("/articles/{article_id}")
def update_article(
    article_id: str,
    payload: AdminArticlePayload,
    current_admin: dict = Depends(get_current_admin),
    db: firestore.Client = Depends(get_db),
):
    try:
        doc_ref = db.collection("news_articles").document(article_id)
        doc = doc_ref.get()
        if not doc.exists:
            raise HTTPException(status_code=404, detail="Article not found")

        old_data = doc.to_dict() or {}
        image_url = _validate_optional_http_url(payload.image_url, "Image URL")
        source_url = _validate_optional_http_url(payload.source_url, "Source URL")
        bilingual = _build_bilingual_article_fields(payload)
        slug_source = bilingual.pop("_slug_source")

        slug = old_data.get("slug")
        old_title = _article_display_title(old_data)
        if not slug or old_title != slug_source:
            slug = generate_unique_slug(db, slug_source)

        now = datetime.now(timezone.utc)
        old_status = old_data.get("status", ArticleStatus.DRAFT.value)
        new_status = payload.status if payload.status in (ArticleStatus.DRAFT.value, ArticleStatus.PUBLISHED.value) else old_status
        is_pinned, priority = _resolve_priority_and_pin(
            is_pinned=payload.is_pinned,
            priority=payload.priority,
            is_breaking=payload.is_breaking,
            existing_pinned=bool(old_data.get("is_pinned", False)),
            existing_priority=int(old_data.get("priority") or 4),
        )
        source_name = (payload.source_name or old_data.get("source_name") or "Self").strip() or "Self"

        update_data = {
            **bilingual,
            "category": payload.category or "General",
            "tags": [t.strip() for t in payload.tags if t and t.strip()],
            "image_url": image_url,
            "source_name": source_name,
            "source_url": source_url or old_data.get("source_url") or old_data.get("original_url") or "",
            "is_breaking": payload.is_breaking,
            "is_pinned": is_pinned,
            "pinned_until": payload.pinned_until if is_pinned else None,
            "priority": priority,
            "status": new_status,
            "slug": slug,
            "updated_at": now,
        }
        if source_url:
            update_data["original_url"] = source_url
        if new_status == ArticleStatus.PUBLISHED.value and not old_data.get("published_at"):
            update_data["published_at"] = now

        doc_ref.update(update_data)
        clear_public_news_cache()

        merged = {**old_data, **update_data}
        notification_result = None
        if new_status == ArticleStatus.PUBLISHED.value and payload.send_notification:
            notification_result = send_breaking_notification(db, _article_display_title(merged), article_id)

        log_admin_action(
            db,
            actor=str(current_admin.get("username") or "admin"),
            action="article.update",
            target_type="article",
            target_id=article_id,
            target_title=_article_display_title(merged),
            details={
                "old_status": old_status,
                "new_status": new_status,
                "category": update_data["category"],
                "is_breaking": payload.is_breaking,
                "is_pinned": is_pinned,
                "priority": priority,
                "notification_sent": bool(notification_result and notification_result.get("sent")),
            },
        )

        serialized = _serialize_article_doc(article_id, merged)
        if notification_result is not None:
            serialized["notification"] = notification_result
        return serialized
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating article: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update article."
        )


class ArticleStatusPayload(BaseModel):
    status: str = Field(pattern="^(draft|published)$")


@router.post("/articles/{article_id}/status")
def set_article_status(
    article_id: str,
    payload: ArticleStatusPayload,
    current_admin: dict = Depends(get_current_admin),
    db: firestore.Client = Depends(get_db),
):
    doc_ref = db.collection("news_articles").document(article_id)
    doc = doc_ref.get()
    if not doc.exists:
        raise HTTPException(status_code=404, detail="Article not found")
    data = doc.to_dict() or {}
    if data.get("status") == ArticleStatus.DELETED.value:
        raise HTTPException(status_code=409, detail="Restore this article from Trash before changing its status.")
    now = datetime.now(timezone.utc)
    updates = {"status": payload.status, "updated_at": now}
    if payload.status == ArticleStatus.PUBLISHED.value and not data.get("published_at"):
        updates["published_at"] = now
    doc_ref.update(updates)
    clear_public_news_cache()
    log_admin_action(
        db,
        actor=str(current_admin.get("username") or "admin"),
        action="article.publish" if payload.status == ArticleStatus.PUBLISHED.value else "article.unpublish",
        target_type="article",
        target_id=article_id,
        target_title=_article_display_title(data),
    )
    return {"id": article_id, "status": payload.status}


class ArticlePinPayload(BaseModel):
    is_pinned: Optional[bool] = None
    priority: Optional[int] = Field(default=None, ge=1, le=5)
    pinned_until: Optional[datetime] = None


@router.post("/articles/{article_id}/pin")
def pin_article(
    article_id: str,
    payload: ArticlePinPayload = Body(default=ArticlePinPayload()),
    current_admin: dict = Depends(get_current_admin),
    db: firestore.Client = Depends(get_db),
):
    doc_ref = db.collection("news_articles").document(article_id)
    doc = doc_ref.get()
    if not doc.exists:
        raise HTTPException(status_code=404, detail="Article not found")
    data = doc.to_dict() or {}
    current_pinned = bool(data.get("is_pinned", False))
    target_pinned = (not current_pinned) if payload.is_pinned is None else bool(payload.is_pinned)
    priority = 1 if target_pinned else (payload.priority if payload.priority is not None else 4)
    if priority == 1 and not target_pinned and payload.priority is None:
        priority = 4
    doc_ref.update({
        "is_pinned": target_pinned,
        "priority": priority,
        "pinned_until": payload.pinned_until if target_pinned else None,
        "updated_at": datetime.now(timezone.utc),
    })
    clear_public_news_cache()
    log_admin_action(
        db,
        actor=str(current_admin.get("username") or "admin"),
        action="article.pin",
        target_type="article",
        target_id=article_id,
        target_title=_article_display_title(data),
        details={"is_pinned": target_pinned, "priority": priority},
    )
    return {"id": article_id, "is_pinned": target_pinned, "priority": priority}


@router.delete("/articles/{article_id}")
def delete_article(
    article_id: str,
    current_admin: dict = Depends(get_current_admin),
    db: firestore.Client = Depends(get_db),
):
    """Soft delete an article into Trash so it is immediately hidden from readers."""
    try:
        doc_ref = db.collection("news_articles").document(article_id)
        doc = doc_ref.get()
        if not doc.exists:
            raise HTTPException(status_code=404, detail="Article not found")
        data = doc.to_dict() or {}
        if data.get("status") == ArticleStatus.DELETED.value:
            return {"id": article_id, "status": ArticleStatus.DELETED.value, "already_deleted": True}
        previous_status = data.get("status") or ArticleStatus.DRAFT.value
        now = datetime.now(timezone.utc)
        actor = str(current_admin.get("username") or "admin")
        doc_ref.update({
            "previous_status": previous_status,
            "status": ArticleStatus.DELETED.value,
            "deleted_at": now,
            "deleted_by": actor,
            "is_pinned": False,
            "updated_at": now,
        })
        clear_public_news_cache()
        log_admin_action(
            db,
            actor=actor,
            action="article.trash",
            target_type="article",
            target_id=article_id,
            target_title=_article_display_title(data),
            details={"previous_status": previous_status},
        )
        return {
            "id": article_id,
            "status": ArticleStatus.DELETED.value,
            "previous_status": previous_status,
            "deleted_at": now.isoformat(),
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error deleting article: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete article."
        )


class RestoreArticlePayload(BaseModel):
    target_status: Optional[str] = Field(default=None, pattern="^(draft|published)$")


@router.post("/articles/{article_id}/restore")
def restore_article(
    article_id: str,
    payload: RestoreArticlePayload = Body(default=RestoreArticlePayload()),
    current_admin: dict = Depends(get_current_admin),
    db: firestore.Client = Depends(get_db),
):
    doc_ref = db.collection("news_articles").document(article_id)
    doc = doc_ref.get()
    if not doc.exists:
        raise HTTPException(status_code=404, detail="Article not found")
    data = doc.to_dict() or {}
    if data.get("status") != ArticleStatus.DELETED.value:
        raise HTTPException(status_code=409, detail="Article is not in Trash.")
    restored_status = payload.target_status or data.get("previous_status") or ArticleStatus.DRAFT.value
    if restored_status == ArticleStatus.DELETED.value:
        restored_status = ArticleStatus.DRAFT.value
    now = datetime.now(timezone.utc)
    updates = {
        "status": restored_status,
        "previous_status": None,
        "deleted_at": None,
        "deleted_by": None,
        "updated_at": now,
    }
    if restored_status == ArticleStatus.PUBLISHED.value and not data.get("published_at"):
        updates["published_at"] = now
    doc_ref.update(updates)
    clear_public_news_cache()
    log_admin_action(
        db,
        actor=str(current_admin.get("username") or "admin"),
        action="article.restore",
        target_type="article",
        target_id=article_id,
        target_title=_article_display_title(data),
        details={"restored_status": restored_status},
    )
    return {"id": article_id, "status": restored_status}


@router.delete(
    "/articles/{article_id}/permanent",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_admin_role)],
)
def permanent_delete_article(
    article_id: str,
    current_admin: dict = Depends(get_current_admin),
    db: firestore.Client = Depends(get_db),
):
    doc_ref = db.collection("news_articles").document(article_id)
    doc = doc_ref.get()
    if not doc.exists:
        raise HTTPException(status_code=404, detail="Article not found")
    data = doc.to_dict() or {}
    if data.get("status") != ArticleStatus.DELETED.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Move the article to Trash before permanently deleting it.",
        )
    doc_ref.delete()
    clear_public_news_cache()
    log_admin_action(
        db,
        actor=str(current_admin.get("username") or "admin"),
        action="article.delete_permanent",
        target_type="article",
        target_id=article_id,
        target_title=_article_display_title(data),
    )
    return None


class BreakingTogglePayload(BaseModel):
    send_notification: bool = False


@router.post("/articles/{article_id}/breaking")
def toggle_breaking_news(
    article_id: str,
    payload: BreakingTogglePayload = Body(default=BreakingTogglePayload()),
    current_admin: dict = Depends(get_current_admin),
    db: firestore.Client = Depends(get_db),
):
    try:
        doc_ref = db.collection("news_articles").document(article_id)
        doc = doc_ref.get()
        if not doc.exists:
            raise HTTPException(status_code=404, detail="Article not found")

        data = doc.to_dict() or {}
        new_breaking_val = not data.get("is_breaking", False)

        doc_ref.update({
            "is_breaking": new_breaking_val,
            "updated_at": datetime.now(timezone.utc),
        })
        clear_public_news_cache()

        notification_result = None
        if new_breaking_val and payload.send_notification and data.get("status") == ArticleStatus.PUBLISHED.value:
            notification_result = send_breaking_notification(db, _article_display_title(data), article_id)

        log_admin_action(
            db,
            actor=str(current_admin.get("username") or "admin"),
            action="article.breaking",
            target_type="article",
            target_id=article_id,
            target_title=_article_display_title(data),
            details={"is_breaking": new_breaking_val, "notification_sent": bool(notification_result and notification_result.get("sent"))},
        )
        res = {"is_breaking": new_breaking_val}
        if notification_result is not None:
            res["notification"] = notification_result
        return res
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error toggling breaking: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to toggle breaking news."
        )


class CategoryPatchPayload(BaseModel):
    category: str = Field(min_length=1, max_length=100)


@router.patch("/articles/{article_id}/category")
def patch_article_category(
    article_id: str,
    payload: CategoryPatchPayload,
    current_admin: dict = Depends(get_current_admin),
    db: firestore.Client = Depends(get_db),
):
    """Quick inline category update — no need to open the full edit modal."""
    try:
        doc_ref = db.collection("news_articles").document(article_id)
        doc = doc_ref.get()
        if not doc.exists:
            raise HTTPException(status_code=404, detail="Article not found")
        data = doc.to_dict() or {}
        doc_ref.update({
            "category": payload.category,
            "updated_at": datetime.now(timezone.utc),
        })
        clear_public_news_cache()
        log_admin_action(
            db,
            actor=str(current_admin.get("username") or "admin"),
            action="article.category",
            target_type="article",
            target_id=article_id,
            target_title=_article_display_title(data),
            details={"old_category": data.get("category"), "new_category": payload.category},
        )
        return {"id": article_id, "category": payload.category}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating category: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to update category.")


class BulkArticleActionPayload(BaseModel):
    article_ids: List[str] = Field(min_length=1, max_length=100)
    action: str = Field(
        pattern="^(trash|restore|delete_permanent|publish|unpublish|set_category|set_breaking|clear_breaking)$"
    )
    category: Optional[str] = Field(default=None, max_length=100)
    target_status: Optional[str] = Field(default=None, pattern="^(draft|published)$")


@router.post("/articles/bulk")
def bulk_article_action(
    payload: BulkArticleActionPayload,
    current_admin: dict = Depends(get_current_admin),
    db: firestore.Client = Depends(get_db),
):
    if payload.action == "set_category" and not (payload.category or "").strip():
        raise HTTPException(status_code=422, detail="Category is required for set_category bulk action.")

    now = datetime.now(timezone.utc)
    actor = str(current_admin.get("username") or "admin")
    processed = 0
    skipped = 0

    for aid in dict.fromkeys(payload.article_ids):
        if not _SAFE_DOC_ID_RE.fullmatch(str(aid)):
            skipped += 1
            continue
        ref = db.collection("news_articles").document(aid)
        doc = ref.get()
        if not doc.exists:
            skipped += 1
            continue
        data = doc.to_dict() or {}
        st = data.get("status")

        if payload.action == "trash":
            if st == ArticleStatus.DELETED.value:
                skipped += 1
                continue
            ref.update({
                "previous_status": st or ArticleStatus.DRAFT.value,
                "status": ArticleStatus.DELETED.value,
                "deleted_at": now,
                "deleted_by": actor,
                "is_pinned": False,
                "updated_at": now,
            })
        elif payload.action == "restore":
            if st != ArticleStatus.DELETED.value:
                skipped += 1
                continue
            restored = payload.target_status or data.get("previous_status") or ArticleStatus.DRAFT.value
            if restored == ArticleStatus.DELETED.value:
                restored = ArticleStatus.DRAFT.value
            updates = {"status": restored, "previous_status": None, "deleted_at": None, "deleted_by": None, "updated_at": now}
            if restored == ArticleStatus.PUBLISHED.value and not data.get("published_at"):
                updates["published_at"] = now
            ref.update(updates)
        elif payload.action == "delete_permanent":
            if current_admin.get("role") != "admin" and not current_admin.get("is_primary"):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Admin privileges are required to permanently delete articles.",
                )
            if st != ArticleStatus.DELETED.value:
                skipped += 1
                continue
            ref.delete()
        elif payload.action == "publish":
            if st == ArticleStatus.DELETED.value:
                skipped += 1
                continue
            updates = {"status": ArticleStatus.PUBLISHED.value, "updated_at": now}
            if not data.get("published_at"):
                updates["published_at"] = now
            ref.update(updates)
        elif payload.action == "unpublish":
            if st == ArticleStatus.DELETED.value:
                skipped += 1
                continue
            ref.update({"status": ArticleStatus.DRAFT.value, "updated_at": now})
        elif payload.action == "set_category":
            if st == ArticleStatus.DELETED.value:
                skipped += 1
                continue
            ref.update({"category": payload.category.strip(), "updated_at": now})
        elif payload.action == "set_breaking":
            if st == ArticleStatus.DELETED.value:
                skipped += 1
                continue
            ref.update({"is_breaking": True, "updated_at": now})
        elif payload.action == "clear_breaking":
            if st == ArticleStatus.DELETED.value:
                skipped += 1
                continue
            ref.update({"is_breaking": False, "updated_at": now})
        processed += 1

    if processed:
        clear_public_news_cache()
        log_admin_action(
            db,
            actor=actor,
            action="article.bulk",
            target_type="article",
            details={
                "bulk_action": payload.action,
                "processed": processed,
                "skipped": skipped,
                "category": payload.category,
            },
        )
    return {"action": payload.action, "processed": processed, "skipped": skipped}


# ── Audit Logs & Push Broadcasts ──────────────────────────────────────────────

@router.get("/audit-logs", dependencies=[Depends(require_primary_admin)])
def list_audit_logs(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=30, ge=1, le=100),
    action: Optional[str] = Query(default=None),
    actor: Optional[str] = Query(default=None),
    db: firestore.Client = Depends(get_db),
):
    docs = list(
        db.collection("admin_audit_logs")
        .order_by("created_at", direction=firestore.Query.DESCENDING)
        .limit(100)
        .stream()
    )
    items = []
    action_filter = (action or "").strip().lower()
    actor_filter = (actor or "").strip().lower()
    for doc in docs:
        data = doc.to_dict() or {}
        if action_filter and action_filter not in str(data.get("action", "")).lower():
            continue
        if actor_filter and actor_filter not in str(data.get("actor", "")).lower():
            continue
        items.append(_serialize_article_doc(doc.id, data))

    total = len(items)
    start = (page - 1) * page_size
    end = start + page_size
    return {"total": total, "page": page, "page_size": page_size, "items": items[start:end]}


_BROADCAST_COOLDOWN_SECONDS = 30
_last_broadcast_at: float = 0.0
_broadcast_lock = threading.Lock()


@router.get("/notifications/stats")
def get_notification_stats(db: firestore.Client = Depends(get_db)):
    try:
        token_count = db.collection("device_tokens").count().get()[0][0].value
    except Exception:
        token_count = len(list(db.collection("device_tokens").stream()))

    recent = []
    try:
        docs = list(
            db.collection("notification_broadcasts")
            .order_by("created_at", direction=firestore.Query.DESCENDING)
            .limit(20)
            .stream()
        )
        recent = [_serialize_article_doc(doc.id, doc.to_dict() or {}) for doc in docs]
    except Exception as exc:
        logger.warning("Failed to list notification broadcasts: %s", exc)

    return {
        "registered_devices": token_count,
        "cooldown_seconds": _BROADCAST_COOLDOWN_SECONDS,
        "last_broadcast_at": recent[0].get("created_at") if recent else None,
        "history": recent,
    }


class BroadcastNotificationPayload(BaseModel):
    title: str = Field(min_length=2, max_length=120)
    body: str = Field(min_length=2, max_length=300)
    article_id: Optional[str] = Field(default=None, max_length=128, pattern=r"^[A-Za-z0-9_-]{1,128}$")
    article_slug: Optional[str] = Field(default=None, max_length=300)


@router.post("/notifications/broadcast", dependencies=[Depends(require_admin_role)])
def broadcast_notification(
    payload: BroadcastNotificationPayload,
    current_admin: dict = Depends(get_current_admin),
    db: firestore.Client = Depends(get_db),
):
    global _last_broadcast_at
    with _broadcast_lock:
        now_mono = time.monotonic()
        elapsed = now_mono - _last_broadcast_at
        if _last_broadcast_at > 0 and elapsed < _BROADCAST_COOLDOWN_SECONDS:
            wait_for = int(_BROADCAST_COOLDOWN_SECONDS - elapsed) + 1
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Please wait {wait_for}s before sending another push broadcast.",
            )
        # Also check latest broadcast timestamp in Firestore so restarts/multi-workers honor cooldown.
        try:
            recent = list(
                db.collection("notification_broadcasts")
                .order_by("created_at", direction=firestore.Query.DESCENDING)
                .limit(1)
                .stream()
            )
            if recent:
                created = (recent[0].to_dict() or {}).get("created_at")
                if isinstance(created, datetime):
                    if created.tzinfo is None:
                        created = created.replace(tzinfo=timezone.utc)
                    db_elapsed = (datetime.now(timezone.utc) - created).total_seconds()
                    if 0 <= db_elapsed < _BROADCAST_COOLDOWN_SECONDS:
                        wait_for = int(_BROADCAST_COOLDOWN_SECONDS - db_elapsed) + 1
                        raise HTTPException(
                            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                            detail=f"Please wait {wait_for}s before sending another push broadcast.",
                        )
        except HTTPException:
            raise
        except Exception:
            pass
        _last_broadcast_at = now_mono

    result = send_fcm_notification(
        db,
        title=payload.title.strip(),
        body=payload.body.strip(),
        article_id=payload.article_id or None,
        article_slug=payload.article_slug or None,
    )
    broadcast_id = str(uuid.uuid4())
    actor = str(current_admin.get("username") or "admin")
    record = {
        "id": broadcast_id,
        "title": payload.title.strip(),
        "body": payload.body.strip(),
        "article_id": payload.article_id or None,
        "article_slug": payload.article_slug or None,
        "sent_by": actor,
        "token_count": result.get("token_count", 0),
        "success_count": result.get("success_count", 0),
        "failure_count": result.get("failure_count", 0),
        "warning": result.get("warning"),
        "created_at": datetime.now(timezone.utc),
    }
    try:
        db.collection("notification_broadcasts").document(broadcast_id).set(record)
    except Exception as exc:
        logger.warning("Failed to record broadcast history: %s", exc)

    log_admin_action(
        db,
        actor=actor,
        action="notification.broadcast",
        target_type="notification",
        target_id=broadcast_id,
        target_title=payload.title.strip(),
        details={
            "token_count": record["token_count"],
            "success_count": record["success_count"],
            "failure_count": record["failure_count"],
        },
    )
    return _serialize_article_doc(broadcast_id, record)


# ── Admin fallback helpers ────────────────────────────────────────────────────
_ADMIN_BACKUP_CACHE_TTL_SECONDS = 900
_admin_backup_cache: tuple[datetime, dict] | None = None


def _paginate_admin_fallback_articles(
    articles: list[dict],
    page: int,
    page_size: int,
    warning: str,
) -> dict | None:
    if not articles:
        return None

    def sort_key(article: dict) -> str:
        return str(
            article.get("created_at")
            or article.get("published_at")
            or article.get("original_published_at")
            or article.get("updated_at")
            or ""
        )

    merged = []
    seen = set()
    for article in sorted(articles, key=sort_key, reverse=True):
        if not isinstance(article, dict):
            continue
        article_id = str(article.get("id") or article.get("slug") or article.get("title") or "")
        if not article_id or article_id in seen:
            continue
        seen.add(article_id)
        merged.append(article)

    start = (page - 1) * page_size
    end = start + page_size
    return {
        "total": len(merged),
        "page": page,
        "page_size": page_size,
        "items": merged[start:end],
        "warning": warning,
    }


def _cached_public_articles_for_admin(page: int, page_size: int) -> dict | None:
    """Return cached public articles when Firestore is unavailable for admin listing."""
    local_date = datetime.now(ZoneInfo(settings.news_timezone)).date().isoformat()
    cache_keys = [
        f"{local_date}:news:homepage:en",
        f"{local_date}:news:homepage:all",
        f"{local_date}:news:homepage:kn",
    ]
    for key in cache_keys:
        cached = get_public_cache(key, allow_stale=True)
        if not isinstance(cached, dict):
            continue
        fallback = _paginate_admin_fallback_articles(
            [*(cached.get("breaking") or []), *(cached.get("latest") or [])],
            page,
            page_size,
            "Showing cached published articles because Firestore is temporarily unavailable.",
        )
        if fallback:
            return fallback
    return None


def _github_backup_articles_for_admin(page: int, page_size: int) -> dict | None:
    """Return articles from the latest GitHub backup when Firestore cannot be read."""
    global _admin_backup_cache
    now = datetime.now(timezone.utc)
    if (
        _admin_backup_cache
        and now - _admin_backup_cache[0] < timedelta(seconds=_ADMIN_BACKUP_CACHE_TTL_SECONDS)
    ):
        cached = _admin_backup_cache[1]
        return _paginate_admin_fallback_articles(
            cached.get("articles", []),
            page,
            page_size,
            cached.get("warning", "Showing articles from the latest backup."),
        )

    if not settings.github_backup_repo or not settings.github_backup_token:
        return None

    headers = {
        "Authorization": f"Bearer {settings.github_backup_token}",
        "Accept": "application/vnd.github+json",
    }
    try:
        list_url = (
            f"https://api.github.com/repos/{settings.github_backup_repo}/contents/backups"
            f"?ref={settings.github_backup_branch or 'main'}"
        )
        with httpx.Client(timeout=20.0, headers=headers) as client:
            listing = client.get(list_url)
            listing.raise_for_status()
            files = [
                item
                for item in listing.json()
                if item.get("type") == "file"
                and item.get("name", "").startswith("firestore_backup_")
                and (item.get("name", "").endswith(".json") or item.get("name", "").endswith(".json.gz"))
            ]
            files.sort(key=lambda item: item.get("name", ""), reverse=True)
            for item in files[:3]:
                file_url = item.get("url")
                if not file_url or not _is_trusted_github_api_url(str(file_url)):
                    continue
                response = client.get(file_url)
                response.raise_for_status()
                encoded = response.json().get("content", "")
                raw_bytes = base64.b64decode(encoded)
                if str(item.get("name", "")).endswith(".gz"):
                    raw_bytes = _safe_gzip_decompress(raw_bytes)
                payload = json.loads(raw_bytes.decode("utf-8"))
                articles = payload.get("news_articles") or []
                fallback = _paginate_admin_fallback_articles(
                    articles,
                    page,
                    page_size,
                    "Showing articles from the latest backup because Firestore is temporarily unavailable.",
                )
                if fallback:
                    _admin_backup_cache = (
                        now,
                        {
                            "articles": articles,
                            "warning": fallback["warning"],
                        },
                    )
                    return fallback
    except Exception as exc:
        logger.warning("GitHub backup admin article fallback failed: %s", exc)
    return None


_admin_live_feed_cache: tuple[datetime, list[dict]] | None = None
_admin_live_feed_lock = threading.Lock()
_ADMIN_LIVE_FEED_TTL_SECONDS = 300


def _live_feed_articles_for_admin(page: int, page_size: int) -> dict | None:
    """Fetch real RSS articles directly when Firestore and backups are unavailable."""
    global _admin_live_feed_cache
    now = datetime.now(timezone.utc)
    if (
        _admin_live_feed_cache
        and now - _admin_live_feed_cache[0] < timedelta(seconds=_ADMIN_LIVE_FEED_TTL_SECONDS)
    ):
        return _paginate_admin_fallback_articles(
            _admin_live_feed_cache[1],
            page,
            page_size,
            "Showing live RSS articles because Firestore is temporarily unavailable.",
        )

    with _admin_live_feed_lock:
        now = datetime.now(timezone.utc)
        if (
            _admin_live_feed_cache
            and now - _admin_live_feed_cache[0] < timedelta(seconds=_ADMIN_LIVE_FEED_TTL_SECONDS)
        ):
            return _paginate_admin_fallback_articles(
                _admin_live_feed_cache[1],
                page,
                page_size,
                "Showing live RSS articles because Firestore is temporarily unavailable.",
            )

        articles = []
        for source_data in DEFAULT_FEEDS:
            source = NewsSource(
                id=source_data["domain"],
                name=source_data["name"],
                domain=source_data["domain"],
                feed_url=source_data["feed_url"],
            )
            fetched, error = _fetch_feed(source)
            if error:
                logger.warning("Live admin feed fallback failed for %s: %s", source.name, error)
                continue
            for raw in fetched:
                title = raw.get("raw_title") or "Untitled"
                content = raw.get("raw_content") or ""
                article_id = hashlib.sha1(str(raw.get("original_url") or title).encode("utf-8")).hexdigest()
                published_at = raw.get("published_at") or now
                articles.append({
                    **raw,
                    "id": article_id,
                    "title": title,
                    "summary": re.sub(r"<[^>]+>", " ", content).strip()[:300],
                    "content": content,
                    "source_name": source.name,
                    "source_domain": source.domain,
                    "source_url": raw.get("original_url") or source.feed_url,
                    "status": ArticleStatus.PUBLISHED.value,
                    "category": "General",
                    "slug": article_id,
                    "created_at": published_at,
                    "updated_at": now,
                })

        if articles:
            _admin_live_feed_cache = (now, articles)

        return _paginate_admin_fallback_articles(
            articles,
            page,
            page_size,
            "Showing live RSS articles because Firestore is temporarily unavailable.",
        )


@router.get("/articles")
def list_admin_articles(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=40, ge=1, le=200),
    q: Optional[str] = Query(default=None),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    category: Optional[str] = Query(default=None),
    is_breaking: Optional[bool] = Query(default=None),
    is_pinned: Optional[bool] = Query(default=None),
    db: firestore.Client = Depends(get_db),
):
    """
    Admin article listing with server-side search and filters (single-field/bounded
    Firestore query + in-memory filtering so no new composite indexes are required).
    By default excludes soft-deleted articles (`status == 'deleted'`) unless
    `status=deleted` or `status=all_including_deleted` is requested.
    """
    page_size = max(1, min(200, page_size))
    normalized_status = (status_filter or "").strip().lower()
    normalized_category = (category or "").strip().lower()
    search_lower = (q or "").strip().lower()
    has_filters = any([
        normalized_status and normalized_status not in ("all",),
        normalized_category and normalized_category not in ("all",),
        bool(search_lower),
        is_breaking is not None,
        is_pinned is not None,
    ])
    try:
        fetch_limit = max(page * page_size + 40, 250 if has_filters else 120)
        fetch_limit = min(fetch_limit, 400)

        if normalized_status == ArticleStatus.DELETED.value:
            # Query only trashed items without compound index
            docs = list(
                db.collection("news_articles")
                .where(filter=firestore.FieldFilter("status", "==", ArticleStatus.DELETED.value))
                .limit(fetch_limit)
                .stream()
            )
            docs.sort(
                key=lambda d: str((d.to_dict() or {}).get("deleted_at") or (d.to_dict() or {}).get("updated_at") or ""),
                reverse=True,
            )
        else:
            docs = list(
                db.collection("news_articles")
                .order_by("created_at", direction=firestore.Query.DESCENDING)
                .limit(fetch_limit)
                .stream()
            )

        filtered = []
        for doc in docs:
            data = doc.to_dict() or {}
            doc_status = str(data.get("status") or ArticleStatus.DRAFT.value).lower()
            if normalized_status == ArticleStatus.DELETED.value:
                if doc_status != ArticleStatus.DELETED.value:
                    continue
            elif normalized_status == "all_including_deleted":
                pass
            elif normalized_status and normalized_status != "all":
                if doc_status != normalized_status:
                    continue
            else:
                if doc_status == ArticleStatus.DELETED.value:
                    continue

            if normalized_category and normalized_category != "all":
                if str(data.get("category") or "General").lower() != normalized_category:
                    continue

            if is_breaking is not None and bool(data.get("is_breaking", False)) != is_breaking:
                continue

            if is_pinned is not None and bool(data.get("is_pinned", False)) != is_pinned:
                continue

            if search_lower:
                haystack = " ".join([
                    str(data.get("title_en") or ""),
                    str(data.get("title_kn") or ""),
                    str(data.get("raw_title") or ""),
                    str(data.get("summary") or ""),
                    str(data.get("summary_en") or ""),
                    str(data.get("summary_kn") or ""),
                    str(data.get("source_name") or ""),
                    str(data.get("category") or ""),
                    " ".join(data.get("tags") or []),
                ]).lower()
                if search_lower not in haystack:
                    continue

            filtered.append(_serialize_article_doc(doc.id, data))

        # Keep pinned items on top inside active News Hub views
        if normalized_status != ArticleStatus.DELETED.value:
            filtered.sort(
                key=lambda item: (
                    0 if item.get("is_pinned") else 1,
                    int(item.get("priority") or 4),
                    item.get("created_at") or "",
                ),
            )
            # Sort non-pinned newest first accurately
            pinned = [x for x in filtered if x.get("is_pinned")]
            unpinned = [x for x in filtered if not x.get("is_pinned")]
            pinned.sort(key=lambda x: str(x.get("published_at") or x.get("created_at") or ""), reverse=True)
            unpinned.sort(key=lambda x: str(x.get("created_at") or x.get("published_at") or ""), reverse=True)
            filtered = pinned + unpinned

        total = len(filtered)
        start = (page - 1) * page_size
        end = start + page_size
        page_items = filtered[start:end]

        return {
            "total": total,
            "page": page,
            "page_size": page_size,
            "items": page_items,
            "capped": len(docs) >= fetch_limit,
        }
    except Exception as e:
        cached = _cached_public_articles_for_admin(page, page_size)
        if cached:
            logger.warning("Falling back to cached public articles for admin list: %s", e)
            return cached
        backup = _github_backup_articles_for_admin(page, page_size)
        if backup:
            logger.warning("Falling back to latest GitHub backup for admin list: %s", e)
            return backup
        live = _live_feed_articles_for_admin(page, page_size)
        if live:
            logger.warning("Falling back to live RSS articles for admin list: %s", e)
            return live
        logger.error(f"Error listing admin articles: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to list articles.")
