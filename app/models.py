"""
app/models.py
─────────────────────────────────────────────────────────────────────
Pydantic models for Firestore documents.
"""

from datetime import datetime, timezone
from enum import Enum
from typing import Optional, List, Dict, Any

from pydantic import BaseModel, Field

# ─────────────────────────────────────────────────────────────────────
#  Enums
# ─────────────────────────────────────────────────────────────────────

class ArticleStatus(str, Enum):
    DRAFT = "draft"
    PENDING_REVIEW = "pending_review"
    PUBLISHED = "published"
    REJECTED = "rejected"
    FAILED = "failed"
    DELETED = "deleted"


class ReviewStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class RunStatus(str, Enum):
    RUNNING = "running"
    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"


class SourceStatus(str, Enum):
    ACTIVE = "active"       
    DEGRADED = "degraded"   
    DISABLED = "disabled"   

def _utcnow() -> datetime:
    return datetime.now(timezone.utc)

# ─────────────────────────────────────────────────────────────────────
#  Models
# ─────────────────────────────────────────────────────────────────────

class NewsSource(BaseModel):
    id: str = Field(default="") # Firestore document ID
    name: str
    domain: str
    feed_url: str
    is_active: bool = True
    last_fetched: Optional[datetime] = None
    consecutive_failures: int = 0
    last_success_at: Optional[datetime] = None
    last_failure_at: Optional[datetime] = None
    last_failure_reason: Optional[str] = None
    retry_count: int = 0

    @property
    def health_status(self) -> str:
        if not self.is_active:
            return SourceStatus.DISABLED.value
        if self.consecutive_failures > 0:
            return SourceStatus.DEGRADED.value
        return SourceStatus.ACTIVE.value

class NewsArticle(BaseModel):
    id: str = Field(default="") # Firestore document ID
    source_id: str
    url_hash: str
    dedup_key: Optional[str] = None
    original_url: str
    content_fingerprint: Optional[str] = None
    
    raw_title: str
    raw_content: Optional[str] = None
    original_language: str = "en"
    title_en: Optional[str] = None
    content_en: Optional[str] = None
    summary_en: Optional[str] = None
    title_kn: Optional[str] = None
    summary_kn: Optional[str] = None
    content_kn: Optional[str] = None
    
    summary: Optional[str] = None
    category: Optional[str] = None
    tags: List[str] = Field(default_factory=list)
    quality_score: float = 0.0
    priority: int = 4
    is_pinned: bool = False
    pinned_until: Optional[datetime] = None

    source_name: Optional[str] = None
    source_url: Optional[str] = None
    
    image_url: Optional[str] = None
    author: Optional[str] = None
    is_breaking: bool = False
    status: str = ArticleStatus.DRAFT.value
    previous_status: Optional[str] = None
    deleted_at: Optional[datetime] = None
    deleted_by: Optional[str] = None
    error_message: Optional[str] = None
    
    slug: Optional[str] = None
    meta_description: Optional[str] = None
    og_title: Optional[str] = None
    og_description: Optional[str] = None
    canonical_url: Optional[str] = None
    
    original_published_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)
    published_at: Optional[datetime] = None

class ReviewQueue(BaseModel):
    id: str = Field(default="")
    article_id: str
    status: str = ReviewStatus.PENDING.value
    reviewer_notes: Optional[str] = None
    created_at: datetime = Field(default_factory=_utcnow)
    reviewed_at: Optional[datetime] = None

class PipelineRun(BaseModel):
    id: str = Field(default="")
    status: str = RunStatus.RUNNING.value
    started_at: datetime = Field(default_factory=_utcnow)
    finished_at: Optional[datetime] = None
    stats: Dict[str, Any] = Field(default_factory=dict)
    error_message: Optional[str] = None
    execution_time_ms: Optional[float] = None

class SchedulerLog(BaseModel):
    id: str = Field(default="")
    job_id: str
    status: str
    message: Optional[str] = None
    scheduled_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=_utcnow)


class AdminAuditLog(BaseModel):
    id: str = Field(default="")
    actor: str
    action: str
    target_type: str
    target_id: Optional[str] = None
    target_title: Optional[str] = None
    details: Dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=_utcnow)
