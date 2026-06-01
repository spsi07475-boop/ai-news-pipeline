"""
app/schemas.py
─────────────────────────────────────────────────────────────────────
Pydantic v2 schemas for all API request/response objects.
"""

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

# ─────────────────────────────────────────────────────────────────────
#  Shared / utility
# ─────────────────────────────────────────────────────────────────────


class MessageResponse(BaseModel):
    message: str


class HealthResponse(BaseModel):
    status: str
    db_ok: bool
    version: str = "2.0.0"


# ─────────────────────────────────────────────────────────────────────
#  NewsSource schemas
# ─────────────────────────────────────────────────────────────────────


class NewsSourceResponse(BaseModel):
    """Full source info including failure-tracking fields."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    domain: str
    feed_url: str
    is_active: bool
    health_status: str  # "active" | "degraded" | "disabled"

    last_fetched: Optional[datetime] = None
    last_success_at: Optional[datetime] = None
    last_failure_at: Optional[datetime] = None
    last_failure_reason: Optional[str] = None

    consecutive_failures: int
    retry_count: int


class SourceHealthSummary(BaseModel):
    """Compact per-source health block used inside the dashboard."""

    id: int
    name: str
    domain: str
    is_active: bool
    health_status: str
    consecutive_failures: int
    retry_count: int
    last_success_at: Optional[datetime] = None
    last_failure_at: Optional[datetime] = None
    last_failure_reason: Optional[str] = None


class SourceHealthCounts(BaseModel):
    """Aggregate counts of source health states for the dashboard."""

    total: int
    active: int
    degraded: int
    disabled: int
    sources: list[SourceHealthSummary]


# ─────────────────────────────────────────────────────────────────────
#  NewsArticle schemas
# ─────────────────────────────────────────────────────────────────────


class NewsArticleSummary(BaseModel):
    """Frontend-ready card for list / homepage views."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    slug: Optional[str] = None
    title: str
    summary: Optional[str] = None
    category: Optional[str] = None
    tags: str = "[]"
    image_url: Optional[str] = None
    author: Optional[str] = None
    is_breaking: bool

    # Source Info
    source_name: str
    source_domain: str
    source_url: str
    original_url: str

    published_at: Optional[datetime] = None


class NewsArticleDetail(NewsArticleSummary):
    """Full article including content and SEO fields."""

    content: Optional[str] = None

    meta_description: Optional[str] = None
    og_title: Optional[str] = None
    og_description: Optional[str] = None
    canonical_url: Optional[str] = None


class PaginatedNews(BaseModel):
    total: int
    page: int
    page_size: int
    items: list[NewsArticleSummary]


# ─────────────────────────────────────────────────────────────────────
#  ReviewQueue schemas
# ─────────────────────────────────────────────────────────────────────


class ReviewQueueItem(BaseModel):
    """Admin queue view."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    article_id: int
    status: str
    reviewer_notes: Optional[str] = None
    created_at: datetime

    # Flattened article info for easy display
    article_title: str
    article_category: Optional[str] = None
    quality_score: float
    source_name: str
    is_breaking: bool


class PaginatedQueue(BaseModel):
    total: int
    page: int
    page_size: int
    items: list[ReviewQueueItem]


class ReviewRequest(BaseModel):
    """Body for single approve/reject endpoints."""

    notes: Optional[str] = Field(default=None, max_length=2000)
    is_breaking: Optional[bool] = None


class BulkReviewRequest(BaseModel):
    """Body for bulk approve."""

    article_ids: list[int]
    notes: Optional[str] = Field(default=None, max_length=2000)


# ─────────────────────────────────────────────────────────────────────
#  PipelineRun schemas
# ─────────────────────────────────────────────────────────────────────


class PipelineRunStats(BaseModel):
    fetched: int = 0
    new_raw: int = 0
    skipped_dedup: int = 0
    translated: int = 0
    summarized: int = 0
    categorized: int = 0
    sent_to_review: int = 0
    failed: int = 0


class PipelineRunResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    status: str
    started_at: datetime
    finished_at: Optional[datetime] = None
    execution_time_ms: Optional[float] = None
    stats: str  # raw JSON – client can parse
    error_message: Optional[str] = None


class PipelineTriggerResponse(BaseModel):
    run_id: int
    message: str
    triggered_by: str


class SourceStatsResponse(BaseModel):
    source_name: str
    fetched: int
    failed: int
    approved: int


# ─────────────────────────────────────────────────────────────────────
#  Dashboard schema
# ─────────────────────────────────────────────────────────────────────


class PipelineMetrics(BaseModel):
    total_runs: int
    successful_runs: int
    failed_runs: int
    partial_runs: int
    success_rate_percentage: float
    avg_execution_time_ms: float


class DashboardResponse(BaseModel):
    metrics: PipelineMetrics
    source_health: SourceHealthCounts
