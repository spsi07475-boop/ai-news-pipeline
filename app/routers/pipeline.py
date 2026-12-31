"""
app/routers/pipeline.py
─────────────────────────────────────────────────────────────────────
Admin endpoints for pipeline runs, review queue, and stats using Firestore.
"""

import logging
import threading
from time import time

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from google.cloud import firestore

from app.database import get_db
from app.models import NewsArticle, PipelineRun, ReviewQueue, ReviewStatus
from app.schemas import (
    BulkReviewRequest,
    MessageResponse,
    PaginatedQueue,
    PipelineRunResponse,
    PipelineTriggerResponse,
    ReviewQueueItem,
    ReviewRequest,
    SourceStatsResponse,
)
from app.services.audit import log_admin_action
from app.services.pipeline import run_pipeline
from app.services.publisher import approve_item, reject_item
from app.security import get_current_admin, require_admin_api_key, require_admin_role
from app.services.firestore_utils import model_from_doc
from app.services.public_cache import clear_public_news_cache

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/admin",
    tags=["Admin Dashboard"],
    dependencies=[Depends(require_admin_api_key)],
)


_sources_cache: tuple[float, dict] | None = None
_SOURCES_CACHE_SECONDS = 300
_trigger_lock = threading.Lock()
_trigger_running = False


def _get_sources_map(db: firestore.Client) -> dict:
    """Local helper: fetch sources from Firestore with short TTL cache (admin only)."""
    global _sources_cache
    if _sources_cache and time() - _sources_cache[0] <= _SOURCES_CACHE_SECONDS:
        return _sources_cache[1]
    try:
        sources = {}
        docs = db.collection("news_sources").stream()
        from app.models import NewsSource
        for doc in docs:
            sources[doc.id] = model_from_doc(NewsSource, doc)
        _sources_cache = (time(), sources)
        return sources
    except Exception:
        return {}


@router.get(
    "/queue",
    response_model=PaginatedQueue,
    summary="List items awaiting review",
)
def get_review_queue(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: firestore.Client = Depends(get_db),
) -> PaginatedQueue:
    base_query = (
        db.collection("review_queue")
        .where(filter=firestore.FieldFilter("status", "==", ReviewStatus.PENDING.value))
    )
    docs = list(
        base_query
        .order_by("created_at", direction=firestore.Query.DESCENDING)
        .limit(page * page_size)
        .stream()
    )
    try:
        total = base_query.count().get()[0][0].value
    except Exception:
        total = len(docs)

    start = (page - 1) * page_size
    end = start + page_size
    items = [model_from_doc(ReviewQueue, doc) for doc in docs[start:end]]

    sources = _get_sources_map(db)

    # Batch-fetch articles in one RPC when Firestore supports get_all to avoid N+1 reads.
    articles_by_id: dict[str, NewsArticle] = {}
    unique_ids = list(dict.fromkeys(item.article_id for item in items if item.article_id))
    if unique_ids and hasattr(db, "get_all"):
        refs = [db.collection("news_articles").document(aid) for aid in unique_ids]
        for article_doc in db.get_all(refs):
            if getattr(article_doc, "exists", False):
                articles_by_id[article_doc.id] = model_from_doc(NewsArticle, article_doc)
    else:
        for aid in unique_ids:
            article_doc = db.collection("news_articles").document(aid).get()
            if getattr(article_doc, "exists", False):
                articles_by_id[aid] = model_from_doc(NewsArticle, article_doc)

    formatted_items = []
    for item in items:
        article = articles_by_id.get(item.article_id)
        if article is not None:
            source = sources.get(article.source_id)

            formatted_items.append(
                ReviewQueueItem(
                    id=item.id,
                    article_id=item.article_id,
                    status=item.status,
                    reviewer_notes=item.reviewer_notes,
                    created_at=item.created_at,
                    article_title=article.title_en or article.raw_title,
                    article_category=article.category,
                    article_summary=article.summary,
                    article_content=article.content_en or article.raw_content,
                    original_url=article.original_url,
                    published_at=article.original_published_at or article.published_at or article.created_at,
                    quality_score=article.quality_score,
                    source_name=source.name if source else "Unknown",
                    is_breaking=article.is_breaking,
                )
            )

    return PaginatedQueue(
        total=total, page=page, page_size=page_size, items=formatted_items
    )


@router.post(
    "/queue/{item_id}/approve",
    response_model=MessageResponse,
    summary="Approve a review item",
)
def approve_queue_item(
    item_id: str,
    body: ReviewRequest,
    current_admin: dict = Depends(get_current_admin),
    db: firestore.Client = Depends(get_db),
) -> MessageResponse:
    item_doc = db.collection("review_queue").document(item_id).get()
    if not item_doc.exists:  # type: ignore[union-attr]
        raise HTTPException(status_code=404, detail="Queue item not found")
        
    item = model_from_doc(ReviewQueue, item_doc)

    try:
        article = approve_item(db, item, is_breaking=body.is_breaking, notes=body.notes)
        clear_public_news_cache()
        log_admin_action(
            db,
            actor=str(current_admin.get("username") or "admin"),
            action="queue.approve",
            target_type="article",
            target_id=item.article_id,
            target_title=article.title_en or article.raw_title,
            details={"queue_id": item_id, "is_breaking": bool(body.is_breaking)},
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return MessageResponse(message=f"Item {item_id} approved and published.")


@router.post(
    "/queue/{item_id}/reject",
    response_model=MessageResponse,
    summary="Reject a review item",
)
def reject_queue_item(
    item_id: str,
    body: ReviewRequest,
    current_admin: dict = Depends(get_current_admin),
    db: firestore.Client = Depends(get_db),
) -> MessageResponse:
    item_doc = db.collection("review_queue").document(item_id).get()
    if not item_doc.exists:  # type: ignore[union-attr]
        raise HTTPException(status_code=404, detail="Queue item not found")
        
    item = model_from_doc(ReviewQueue, item_doc)

    try:
        article = reject_item(db, item, notes=body.notes)
        log_admin_action(
            db,
            actor=str(current_admin.get("username") or "admin"),
            action="queue.reject",
            target_type="article",
            target_id=item.article_id,
            target_title=article.title_en or article.raw_title,
            details={"queue_id": item_id},
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return MessageResponse(message=f"Item {item_id} rejected.")


@router.post(
    "/queue/bulk-approve",
    response_model=MessageResponse,
    summary="Bulk approve review items",
)
def bulk_approve_queue_items(
    body: BulkReviewRequest,
    current_admin: dict = Depends(get_current_admin),
    db: firestore.Client = Depends(get_db),
) -> MessageResponse:
    approved_count = 0
    for article_id in body.article_ids:
        docs = list(db.collection("review_queue").where(filter=firestore.FieldFilter("article_id", "==", article_id)).where(filter=firestore.FieldFilter("status", "==", ReviewStatus.PENDING.value)).limit(1).stream())
        if docs:
            item = model_from_doc(ReviewQueue, docs[0])
            try:
                approve_item(db, item, notes=body.notes)
                approved_count += 1
            except ValueError as exc:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    if approved_count:
        clear_public_news_cache()
        log_admin_action(
            db,
            actor=str(current_admin.get("username") or "admin"),
            action="queue.approve",
            target_type="queue",
            details={"bulk": True, "count": approved_count},
        )

    return MessageResponse(message=f"{approved_count} items approved and published.")


@router.post(
    "/queue/bulk-reject",
    response_model=MessageResponse,
    summary="Bulk reject review items",
)
def bulk_reject_queue_items(
    body: BulkReviewRequest,
    current_admin: dict = Depends(get_current_admin),
    db: firestore.Client = Depends(get_db),
) -> MessageResponse:
    rejected_count = 0
    for article_id in body.article_ids:
        docs = list(db.collection("review_queue").where(filter=firestore.FieldFilter("article_id", "==", article_id)).where(filter=firestore.FieldFilter("status", "==", ReviewStatus.PENDING.value)).limit(1).stream())
        if docs:
            item = model_from_doc(ReviewQueue, docs[0])
            try:
                reject_item(db, item, notes=body.notes)
                rejected_count += 1
            except ValueError as exc:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    if rejected_count:
        log_admin_action(
            db,
            actor=str(current_admin.get("username") or "admin"),
            action="queue.reject",
            target_type="queue",
            details={"bulk": True, "count": rejected_count},
        )

    return MessageResponse(message=f"{rejected_count} items rejected.")


def _run_pipeline_background(db: firestore.Client, actor: str, run_id: str) -> None:
    global _trigger_running
    try:
        run = run_pipeline(db, triggered_by="api", run_id=run_id)
        log_admin_action(
            db,
            actor=actor,
            action="pipeline.trigger",
            target_type="pipeline",
            target_id=run.id,
            details={"status": run.status, "trigger_id": run_id},
        )
    except Exception:
        logger.exception("Background pipeline trigger failed (run_id=%s)", run_id)
    finally:
        with _trigger_lock:
            _trigger_running = False


@router.post(
    "/trigger",
    response_model=PipelineTriggerResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Trigger the pipeline manually",
)
def trigger_pipeline(
    background_tasks: BackgroundTasks,
    current_admin: dict = Depends(require_admin_role),
    db: firestore.Client = Depends(get_db),
) -> PipelineTriggerResponse:
    global _trigger_running
    # Check if we are running in Mock Database Mode to return instantly.
    # This prevents hitting Groq rate limits or Google Translate captchas during local validation.
    from app.database import MockFirestoreClient, get_database_runtime_status
    if isinstance(db, MockFirestoreClient):
        from app.models import RunStatus
        from datetime import datetime, timezone
        mock_run_id = "mock-run-123"
        runtime = get_database_runtime_status()
        warning = (
            "Real Firestore is unavailable, so this refresh only touched local mock data. "
            "Enable billing or wait for the Firestore quota reset before expecting live app updates."
        )
        if runtime.get("last_error"):
            warning = f"{warning} Last Firestore error: {runtime['last_error']}"
        db.collection("pipeline_runs").document(mock_run_id).set({
            "started_at": datetime.now(timezone.utc),
            "finished_at": datetime.now(timezone.utc),
            "status": RunStatus.SUCCESS.value,
            "triggered_by": "api",
            "stats": {"source_stats": {}, "mock_mode": True, "warning": warning}
        })
        return PipelineTriggerResponse(
            run_id=mock_run_id,
            message="Pipeline refresh ran in local mock mode only.",
            triggered_by="api",
            mock_mode=True,
            warning=warning,
        )

    with _trigger_lock:
        if _trigger_running:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A pipeline run is already in progress.",
            )
        _trigger_running = True

    run_id = db.collection("pipeline_runs").document().id
    actor = str(current_admin.get("username") or "admin")
    background_tasks.add_task(_run_pipeline_background, db, actor, run_id)
    return PipelineTriggerResponse(
        run_id=run_id,
        message="Pipeline refresh started in the background.",
        triggered_by="api",
    )


@router.get(
    "/runs",
    response_model=list[PipelineRunResponse],
    summary="List recent pipeline runs",
)
def list_runs(
    limit: int = Query(default=10, ge=1, le=100),
    db: firestore.Client = Depends(get_db),
) -> list[PipelineRunResponse]:
    docs = list(db.collection("pipeline_runs").order_by("started_at", direction=firestore.Query.DESCENDING).limit(limit).stream())
    runs = [model_from_doc(PipelineRun, doc) for doc in docs]
    return [PipelineRunResponse.model_validate(r.model_dump()) for r in runs]


@router.get(
    "/stats",
    response_model=list[SourceStatsResponse],
    summary="Get statistics per news source",
)
def get_source_stats(
    db: firestore.Client = Depends(get_db),
) -> list[SourceStatsResponse]:
    docs = list(db.collection("pipeline_runs").order_by("started_at", direction=firestore.Query.DESCENDING).limit(1).stream())
    if not docs:
        return []
        
    latest_run = model_from_doc(PipelineRun, docs[0])
    stats_dict = latest_run.stats if isinstance(latest_run.stats, dict) else {}
    source_stats = stats_dict.get("source_stats", {})

    res = []
    for source_name, data in source_stats.items():
        res.append(
            SourceStatsResponse(
                source_name=source_name,
                fetched=data.get("fetched", 0),
                failed=data.get("failed", 0),
                approved=data.get("approved", 0),
            )
        )
    return res
