"""
app/routers/pipeline.py
─────────────────────────────────────────────────────────────────────
Admin endpoints for pipeline runs, review queue, and stats.
"""

import logging

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session, joinedload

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

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin", tags=["Admin Dashboard"])


# ─────────────────────────────────────────────────────────────────────
#  Review Queue
# ─────────────────────────────────────────────────────────────────────


@router.get(
    "/queue",
    response_model=PaginatedQueue,
    summary="List items awaiting review",
)
def get_review_queue(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> PaginatedQueue:
    query = (
        db.query(ReviewQueue)
        .options(joinedload(ReviewQueue.article).joinedload(NewsArticle.source))
        .filter(ReviewQueue.status == ReviewStatus.PENDING)
    )
    total = query.count()
    items = (
        query.order_by(ReviewQueue.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    formatted_items = []
    for item in items:
        formatted_items.append(
            ReviewQueueItem(
                id=item.id,
                article_id=item.article_id,
                status=item.status,
                reviewer_notes=item.reviewer_notes,
                created_at=item.created_at,
                article_title=item.article.title_en or item.article.raw_title,
                article_category=item.article.category,
                quality_score=item.article.quality_score,
                source_name=item.article.source.name,
                is_breaking=item.article.is_breaking,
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
    item_id: int,
    body: ReviewRequest,
    db: Session = Depends(get_db),
) -> MessageResponse:
    item = db.query(ReviewQueue).filter(ReviewQueue.id == item_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Queue item not found")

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
    item_id: int,
    body: ReviewRequest,
    db: Session = Depends(get_db),
) -> MessageResponse:
    item = db.query(ReviewQueue).filter(ReviewQueue.id == item_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Queue item not found")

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
    db: Session = Depends(get_db),
) -> MessageResponse:
    items = db.query(ReviewQueue).filter(
        ReviewQueue.article_id.in_(body.article_ids)
    ).all()
    approved_count = 0
    for item in items:
        if item.status == ReviewStatus.PENDING:
            approve_item(db, item, notes=body.notes)
            approved_count += 1

    return MessageResponse(message=f"{approved_count} items approved and published.")


# ─────────────────────────────────────────────────────────────────────
#  Pipeline Runs & Stats
# ─────────────────────────────────────────────────────────────────────


@router.post(
    "/trigger",
    response_model=PipelineTriggerResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Trigger the pipeline manually",
)
def trigger_pipeline(
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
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
    db: Session = Depends(get_db),
) -> list[PipelineRunResponse]:
    runs = db.query(PipelineRun).order_by(PipelineRun.id.desc()).limit(limit).all()
    return [PipelineRunResponse.model_validate(r) for r in runs]


@router.get(
    "/stats",
    response_model=list[SourceStatsResponse],
    summary="Get statistics per news source",
)
def get_source_stats(
    db: Session = Depends(get_db),
) -> list[SourceStatsResponse]:
    # A crude aggregation from the latest PipelineRun
    latest_run = db.query(PipelineRun).order_by(PipelineRun.id.desc()).first()
    if not latest_run:
        return []

    stats_dict = latest_run.get_stats()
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
