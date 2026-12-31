"""
app/schemas.py
─────────────────────────────────────────────────────────────────────
Pydantic v2 schemas for all API request/response objects.
"""

from datetime import datetime
from typing import Optional, Any

from pydantic import BaseModel, ConfigDict, Field


class MessageResponse(BaseModel):
    message: str


class HealthResponse(BaseModel):
    status: str
    db_ok: bool
    version: str = "2.0.0"
    db_mode: str = "unknown"
    warning: Optional[str] = None


class NewsSourceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    domain: str
    feed_url: str
    is_active: bool
    health_status: str

    last_fetched: Optional[datetime] = None
    last_success_at: Optional[datetime] = None
    last_failure_at: Optional[datetime] = None
    last_failure_reason: Optional[str] = None

    consecutive_failures: int
    retry_count: int


class SourceHealthSummary(BaseModel):
    id: str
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
    total: int
    active: int
    degraded: int
    disabled: int
    sources: list[SourceHealthSummary]


class NewsArticleSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    slug: Optional[str] = None
    title: str
    summary: Optional[str] = None
    category: Optional[str] = None
    tags: Any = []
    image_url: Optional[str] = None
    author: Optional[str] = None
    is_breaking: bool
    language: str = "en"

    source_name: str
    source_domain: str
    source_url: str
    original_url: str

    original_published_at: Optional[datetime] = None
    published_at: Optional[datetime] = None
    uploaded_at: Optional[datetime] = None


class NewsArticleDetail(NewsArticleSummary):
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


class ReviewQueueItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    article_id: str
    status: str
    reviewer_notes: Optional[str] = None
    created_at: datetime

    article_title: str
    article_category: Optional[str] = None
    article_summary: Optional[str] = None
    article_content: Optional[str] = None
    original_url: Optional[str] = None
    published_at: Optional[datetime] = None
    quality_score: float
    source_name: str
    is_breaking: bool


class PaginatedQueue(BaseModel):
    total: int
    page: int
    page_size: int
    items: list[ReviewQueueItem]


class ReviewRequest(BaseModel):
    notes: Optional[str] = Field(default=None, max_length=2000)
    is_breaking: Optional[bool] = None


class BulkReviewRequest(BaseModel):
    article_ids: list[str] = Field(min_length=1, max_length=100)
    notes: Optional[str] = Field(default=None, max_length=2000)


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

    id: str
    status: str
    started_at: datetime
    finished_at: Optional[datetime] = None
    execution_time_ms: Optional[float] = None
    stats: Any
    error_message: Optional[str] = None


class PipelineTriggerResponse(BaseModel):
    run_id: str
    message: str
    triggered_by: str
    mock_mode: bool = False
    warning: Optional[str] = None


class SourceStatsResponse(BaseModel):
    source_name: str
    fetched: int
    failed: int
    approved: int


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
