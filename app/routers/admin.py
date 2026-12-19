"""
app/routers/admin.py
─────────────────────────────────────────────────────────────────────
Admin endpoints for monitoring pipeline health, source metrics, and scheduling using Firestore.
"""

import logging
import httpx
import base64
import json
import uuid
import re
import hashlib
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from typing import Optional, List
from pydantic import BaseModel, Field

from fastapi import APIRouter, Depends, HTTPException, status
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
from app.services.monitoring import get_source_health_counts, get_source_health_summary
from app.services.maintenance import archive_old_published_articles, get_database_health, live_news_cutoff
from app.services.scheduler import get_scheduler_status
from app.security import require_admin_api_key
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
            .limit(200)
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
    
    resp = httpx.get(url, headers=headers, timeout=10.0)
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


@router.post("/archives/run")
def run_news_archive(db: firestore.Client = Depends(get_db)):
    """Archive older published news now; deletion only follows a successful upload."""
    try:
        return archive_old_published_articles(db)
    except Exception as exc:
        logger.error("Manual news archive failed: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=503,
            detail="Archive could not be verified, so no older news was deleted.",
        ) from exc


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
    
    resp = httpx.get(url, headers=headers, timeout=10.0)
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


def send_breaking_notification(db: firestore.Client, title: str, article_id: str):
    try:
        from firebase_admin import messaging
    except ImportError:
        logger.warning("firebase_admin.messaging could not be imported. Skipping notification.")
        return

    try:
        docs = list(db.collection("device_tokens").stream())
        tokens = [doc.to_dict().get("token") for doc in docs if doc.to_dict() and doc.to_dict().get("token")]
        
        if not tokens:
            logger.info("No registered device tokens found. Skipping FCM notification.")
            return

        article_slug = str(article_id)
        article_doc = db.collection("news_articles").document(str(article_id)).get()
        if article_doc.exists:
            article_slug = str((article_doc.to_dict() or {}).get("slug") or article_id)

        logger.info("Sending breaking-news FCM notification to %s devices...", len(tokens))
        
        # Batch size for MulticastMessage is 500
        batch_size = 500
        for i in range(0, len(tokens), batch_size):
            chunk = tokens[i : i + batch_size]
            message = messaging.MulticastMessage(
                notification=messaging.Notification(
                    title="Samaya Patrika • Breaking News",
                    body=title,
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
                data={
                    "articleId": str(article_id),
                    "articleSlug": article_slug,
                },
                tokens=chunk,
            )
            response = messaging.send_multicast(message)
            logger.info("FCM batch sent: %s success, %s failure", response.success_count, response.failure_count)
    except Exception:
        logger.exception("Failed to send breaking-news notification.")


class AdminArticlePayload(BaseModel):
    title: str = Field(min_length=3, max_length=300)
    summary: Optional[str] = Field(default="", max_length=1000)
    content: Optional[str] = Field(default="", max_length=50_000)
    category: Optional[str] = Field(default="General", max_length=100)
    image_url: Optional[str] = Field(default="", max_length=2000)
    source_name: Optional[str] = Field(default="Self", max_length=200)
    source_url: Optional[str] = Field(default="", max_length=2000)
    is_breaking: bool = False
    tags: List[str] = Field(default_factory=list, max_length=30)


@router.post("/articles")
def create_article(
    payload: AdminArticlePayload,
    db: firestore.Client = Depends(get_db),
):
    try:
        # Check / Create default manual source
        source_ref = db.collection("news_sources").document("admin")
        if not source_ref.get().exists:
            source_ref.set({
                "id": "admin",
                "name": payload.source_name or "Admin Manual",
                "domain": "samayapatrika.app",
                "feed_url": "",
                "is_active": True,
                "consecutive_failures": 0,
            })
            
        slug = generate_unique_slug(db, payload.title)
        url_hash = hashlib.md5(slug.encode('utf-8')).hexdigest()
        article_id = str(uuid.uuid4())
        
        now = datetime.now(timezone.utc)
        
        is_kannada = bool(re.search(r"[\u0C80-\u0CFF]", f"{payload.title} {payload.content or ''}"))
        article_data = {
            "id": article_id,
            "source_id": "admin",
            "url_hash": url_hash,
            "dedup_key": url_hash,
            "original_url": payload.source_url or f"https://samayapatrika.app/article/{slug}",
            "raw_title": payload.title,
            "title_en": None if is_kannada else payload.title,
            "raw_content": payload.content,
            "content_en": None if is_kannada else payload.content,
            "summary": payload.summary if not is_kannada else None,
            "original_language": "kn" if is_kannada else "en",
            "category": payload.category or "General",
            "tags": payload.tags,
            "image_url": payload.image_url,
            "author": "Administrator",
            "is_breaking": payload.is_breaking,
            "status": ArticleStatus.PUBLISHED.value, # Published directly
            "slug": slug,
            "quality_score": 10.0,
            "priority": 1 if payload.is_breaking else 4,
            "created_at": now,
            "updated_at": now,
            "published_at": now,
        }
        
        db.collection("news_articles").document(article_id).set(article_data)
        clear_public_news_cache()
        
        if payload.is_breaking:
            send_breaking_notification(db, payload.title, article_id)
            
        return article_data
    except Exception as e:
        logger.error(f"Error creating manual article: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to create article: {str(e)}"
        )


@router.put("/articles/{article_id}")
def update_article(
    article_id: str,
    payload: AdminArticlePayload,
    db: firestore.Client = Depends(get_db),
):
    try:
        doc_ref = db.collection("news_articles").document(article_id)
        doc = doc_ref.get()
        if not doc.exists:
            raise HTTPException(status_code=404, detail="Article not found")
            
        old_data = doc.to_dict() or {}
        
        # If title changed, update slug
        slug = old_data.get("slug")
        if not slug or old_data.get("raw_title") != payload.title:
            slug = generate_unique_slug(db, payload.title)
            
        now = datetime.now(timezone.utc)
        
        is_kannada = bool(re.search(r"[\u0C80-\u0CFF]", f"{payload.title} {payload.content or ''}"))
        update_data = {
            "raw_title": payload.title,
            "title_en": None if is_kannada else payload.title,
            "raw_content": payload.content,
            "content_en": None if is_kannada else payload.content,
            "summary": payload.summary if not is_kannada else None,
            "original_language": "kn" if is_kannada else "en",
            "category": payload.category or "General",
            "tags": payload.tags,
            "image_url": payload.image_url,
            "is_breaking": payload.is_breaking,
            "slug": slug,
            "updated_at": now,
        }
        
        # If breaking toggled true, send notification
        was_breaking = old_data.get("is_breaking", False)
        if payload.is_breaking and not was_breaking:
            send_breaking_notification(db, payload.title, article_id)
            
        doc_ref.update(update_data)
        clear_public_news_cache()
        
        # Return merged dict
        merged = {**old_data, **update_data}
        merged = {**old_data, **update_data}
        # convert datetimes to iso strings for json compatibility
        for k, v in merged.items():
            if isinstance(v, datetime):
                merged[k] = v.isoformat()
        return merged
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating article: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to update article: {str(e)}"
        )


@router.delete("/articles/{article_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_article(
    article_id: str,
    db: firestore.Client = Depends(get_db),
):
    try:
        doc_ref = db.collection("news_articles").document(article_id)
        if not doc_ref.get().exists:
            raise HTTPException(status_code=404, detail="Article not found")
        doc_ref.delete()
        clear_public_news_cache()
        return None
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error deleting article: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to delete article: {str(e)}"
        )


@router.post("/articles/{article_id}/breaking")
def toggle_breaking_news(
    article_id: str,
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
            "updated_at": datetime.now(timezone.utc)
        })
        clear_public_news_cache()
        
        if new_breaking_val:
            title = data.get("title_en") or data.get("raw_title") or "Breaking News"
            send_breaking_notification(db, title, article_id)
            
        return {"is_breaking": new_breaking_val}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error toggling breaking: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to toggle breaking news: {str(e)}"
        )


class CategoryPatchPayload(BaseModel):
    category: str = Field(min_length=1, max_length=100)


@router.patch("/articles/{article_id}/category")
def patch_article_category(
    article_id: str,
    payload: CategoryPatchPayload,
    db: firestore.Client = Depends(get_db),
):
    """Quick inline category update — no need to open the full edit modal."""
    try:
        doc_ref = db.collection("news_articles").document(article_id)
        if not doc_ref.get().exists:
            raise HTTPException(status_code=404, detail="Article not found")
        doc_ref.update({
            "category": payload.category,
            "updated_at": datetime.now(timezone.utc),
        })
        clear_public_news_cache()
        return {"id": article_id, "category": payload.category}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating category: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to update category: {str(e)}")


# ── Auto-backup trigger ────────────────────────────────────────────────────────
# Called after article operations when the collection is growing large.
_BACKUP_THRESHOLD = 500  # trigger a GitHub backup when published articles exceed this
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
                and item.get("name", "").endswith(".json")
            ]
            files.sort(key=lambda item: item.get("name", ""), reverse=True)
            for item in files[:3]:
                file_url = item.get("url")
                if not file_url:
                    continue
                response = client.get(file_url)
                response.raise_for_status()
                encoded = response.json().get("content", "")
                payload = json.loads(base64.b64decode(encoded).decode("utf-8"))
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


def _live_feed_articles_for_admin(page: int, page_size: int) -> dict | None:
    """Fetch real RSS articles directly when Firestore and backups are unavailable."""
    articles = []
    now = datetime.now(timezone.utc)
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

    return _paginate_admin_fallback_articles(
        articles,
        page,
        page_size,
        "Showing live RSS articles because Firestore is temporarily unavailable.",
    )


_BACKUP_CHECK_INTERVAL_SECONDS = 1800
_last_backup_check_at: datetime | None = None


def _maybe_trigger_backup(db: firestore.Client) -> None:
    """Throttled fire-and-forget backup check so GET /admin/articles stays fast."""
    global _last_backup_check_at
    now = datetime.now(timezone.utc)
    if (
        _last_backup_check_at is not None
        and (now - _last_backup_check_at).total_seconds() < _BACKUP_CHECK_INTERVAL_SECONDS
    ):
        return
    _last_backup_check_at = now

    import threading

    def _run_check() -> None:
        try:
            count_docs = list(
                db.collection("news_articles")
                  .where(filter=firestore.FieldFilter("status", "==", "published"))
                  .limit(_BACKUP_THRESHOLD + 1)
                  .stream()
            )
            if len(count_docs) > _BACKUP_THRESHOLD:
                from app.services.backup import backup_firestore_to_github
                logger.info(
                    "Article count (%d) exceeded threshold (%d). Triggering auto-backup to GitHub.",
                    len(count_docs),
                    _BACKUP_THRESHOLD,
                )
                backup_firestore_to_github()
        except Exception as exc:
            logger.warning("Auto-backup check failed (non-critical): %s", exc)

    threading.Thread(target=_run_check, name="auto-backup-check", daemon=True).start()


@router.get("/articles")
def list_admin_articles(
    page: int = 1,
    page_size: int = 100,
    db: firestore.Client = Depends(get_db),
):
    """
    Admin article listing — returns ALL articles (published + failed + rejected),
    paginated. Minimum page_size enforced at 40, maximum at 200.
    Also triggers a background GitHub backup if the collection is getting large.
    """
    page_size = max(40, min(200, page_size))
    try:
        query = (
            db.collection("news_articles")
              .order_by("created_at", direction=firestore.Query.DESCENDING)
              .limit(page * page_size)
        )
        docs = list(query.stream())
        try:
            total = db.collection("news_articles").count().get()[0][0].value
        except Exception:
            total = len(docs)
        start = (page - 1) * page_size
        end = start + page_size
        page_docs = docs[start:end]

        articles = []
        for doc in page_docs:
            data = doc.to_dict() or {}
            # Serialize datetimes
            for k, v in data.items():
                if isinstance(v, datetime):
                    data[k] = v.isoformat()
            data["id"] = doc.id
            articles.append(data)

        # Trigger backup check in background (non-blocking)
        _maybe_trigger_backup(db)

        return {"total": total, "page": page, "page_size": page_size, "items": articles}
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
        raise HTTPException(status_code=500, detail=f"Failed to list articles: {str(e)}")
