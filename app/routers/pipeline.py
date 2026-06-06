"""
app/routers/pipeline.py
─────────────────────────────────────────────────────────────────────
Admin endpoints for pipeline runs, review queue, and stats using Firestore.
"""

import logging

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
from app.services.pipeline import run_pipeline
from app.services.publisher import approve_item, reject_item
from app.routers.news import _get_sources_map

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin", tags=["Admin Dashboard"])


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
    
    docs = list(db.collection("review_queue").where(filter=firestore.FieldFilter("status", "==", ReviewStatus.PENDING.value)).order_by("created_at", direction=firestore.Query.DESCENDING).stream())
    total = len(docs)
    
    start = (page - 1) * page_size
    end = start + page_size
    items = [ReviewQueue(id=doc.id, **doc.to_dict()) for doc in docs[start:end]]
    
    sources = _get_sources_map(db)

    formatted_items = []
    for item in items:
        # Fetch article
        article_doc = db.collection("news_articles").document(item.article_id).get()
        if article_doc.exists:
            article = NewsArticle(id=article_doc.id, **article_doc.to_dict())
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
    db: firestore.Client = Depends(get_db),
) -> MessageResponse:
    item_doc = db.collection("review_queue").document(item_id).get()
    if not item_doc.exists:
        raise HTTPException(status_code=404, detail="Queue item not found")
        
    item = ReviewQueue(id=item_doc.id, **item_doc.to_dict())

    try:
        approve_item(db, item, is_breaking=body.is_breaking, notes=body.notes)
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
    db: firestore.Client = Depends(get_db),
) -> MessageResponse:
    item_doc = db.collection("review_queue").document(item_id).get()
    if not item_doc.exists:
        raise HTTPException(status_code=404, detail="Queue item not found")
        
    item = ReviewQueue(id=item_doc.id, **item_doc.to_dict())

    try:
        reject_item(db, item, notes=body.notes)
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
    db: firestore.Client = Depends(get_db),
) -> MessageResponse:
    approved_count = 0
    for article_id in body.article_ids:
        docs = list(db.collection("review_queue").where(filter=firestore.FieldFilter("article_id", "==", article_id)).where(filter=firestore.FieldFilter("status", "==", ReviewStatus.PENDING.value)).limit(1).stream())
        if docs:
            item = ReviewQueue(id=docs[0].id, **docs[0].to_dict())
            approve_item(db, item, notes=body.notes)
            approved_count += 1

    return MessageResponse(message=f"{approved_count} items approved and published.")


@router.post(
    "/trigger",
    response_model=PipelineTriggerResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Trigger the pipeline manually",
)
def trigger_pipeline(
    background_tasks: BackgroundTasks,
    db: firestore.Client = Depends(get_db),
) -> PipelineTriggerResponse:
    run = run_pipeline(db, triggered_by="api")
    return PipelineTriggerResponse(
        run_id=run.id,
        message="Pipeline has been triggered synchronously (for testing/demo)",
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
    runs = [PipelineRun(id=doc.id, **doc.to_dict()) for doc in docs]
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
        
    latest_run = PipelineRun(id=docs[0].id, **docs[0].to_dict())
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
