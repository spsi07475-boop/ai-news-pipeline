"""
app/models.py
─────────────────────────────────────────────────────────────────────
SQLAlchemy ORM models for the news pipeline.
"""

import json
from datetime import datetime, timezone
from enum import Enum

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

# ─────────────────────────────────────────────────────────────────────
#  Enums
# ─────────────────────────────────────────────────────────────────────


class ArticleStatus(str, Enum):
    DRAFT = "draft"
    PENDING_REVIEW = "pending_review"
    PUBLISHED = "published"
    REJECTED = "rejected"
    FAILED = "failed"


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
    """Computed health status for a NewsSource."""

    ACTIVE = "active"       # is_active=True, 0 consecutive failures
    DEGRADED = "degraded"   # is_active=True, 1+ consecutive failures
    DISABLED = "disabled"   # is_active=False (auto or manual)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _empty_json_list() -> str:
    return "[]"


def _empty_json_obj() -> str:
    return "{}"


# ─────────────────────────────────────────────────────────────────────
#  NewsSource
# ─────────────────────────────────────────────────────────────────────


class NewsSource(Base):
    __tablename__ = "news_sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    domain: Mapped[str] = mapped_column(
        String(200), nullable=False, unique=True, index=True
    )
    feed_url: Mapped[str] = mapped_column(String(2048), nullable=False)

    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_fetched: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)

    # ── Failure tracking (new) ─────────────────────────────────────
    last_success_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_failure_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)

    articles: Mapped[list["NewsArticle"]] = relationship(
        "NewsArticle", back_populates="source"
    )

    @property
    def health_status(self) -> str:
        """Computed health label (not stored in DB)."""
        if not self.is_active:
            return SourceStatus.DISABLED.value
        if self.consecutive_failures > 0:
            return SourceStatus.DEGRADED.value
        return SourceStatus.ACTIVE.value

    def __repr__(self) -> str:
        return f"<NewsSource id={self.id} domain={self.domain} health={self.health_status}>"


# ─────────────────────────────────────────────────────────────────────
#  NewsArticle
# ─────────────────────────────────────────────────────────────────────


class NewsArticle(Base):
    """The main entity storing content and metadata."""

    __tablename__ = "news_articles"
    __table_args__ = (
        Index("ix_news_articles_created_at", "created_at"),
        Index("ix_news_articles_category_status_published", "category", "status", "published_at"),
        Index("ix_news_articles_status_created_at", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)

    # ── Source & Deduplication ─────────────────────────────────────
    source_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("news_sources.id"), nullable=False
    )
    source: Mapped["NewsSource"] = relationship("NewsSource", back_populates="articles")

    url_hash: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, index=True
    )
    dedup_key: Mapped[str | None] = mapped_column(
        String(64), unique=True, nullable=True, index=True
    )
    original_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    content_fingerprint: Mapped[str | None] = mapped_column(
        String(64), nullable=True, index=True
    )

    # ── Content ────────────────────────────────────────────────────
    raw_title: Mapped[str] = mapped_column(Text, nullable=False)
    raw_content: Mapped[str | None] = mapped_column(Text, nullable=True)
    original_language: Mapped[str] = mapped_column(String(10), default="en")

    title_en: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_en: Mapped[str | None] = mapped_column(Text, nullable=True)

    # ── AI Processing ──────────────────────────────────────────────
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    category: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    tags: Mapped[str] = mapped_column(Text, default=_empty_json_list, nullable=False)
    quality_score: Mapped[float] = mapped_column(Float, default=0.0)

    # ── Images & Status ────────────────────────────────────────────
    image_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    author: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_breaking: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    status: Mapped[str] = mapped_column(
        String(30), default=ArticleStatus.DRAFT, nullable=False, index=True
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    # ── SEO ────────────────────────────────────────────────────────
    slug: Mapped[str | None] = mapped_column(
        String(512), unique=True, index=True, nullable=True
    )
    meta_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    og_title: Mapped[str | None] = mapped_column(String(512), nullable=True)
    og_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    canonical_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)

    # ── Timestamps ─────────────────────────────────────────────────
    original_published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )

    review_item: Mapped["ReviewQueue"] = relationship(
        "ReviewQueue", back_populates="article", uselist=False
    )

    def get_tags(self) -> list[str]:
        try:
            return json.loads(self.tags)
        except Exception:
            return []

    def set_tags(self, tags: list[str]) -> None:
        self.tags = json.dumps(tags)

    def __repr__(self) -> str:
        return f"<NewsArticle id={self.id} status={self.status!r}>"


# ─────────────────────────────────────────────────────────────────────
#  ReviewQueue
# ─────────────────────────────────────────────────────────────────────


class ReviewQueue(Base):
    """Tracks articles awaiting admin review."""

    __tablename__ = "review_queue"
    __table_args__ = (
        Index("ix_review_queue_article_id", "article_id"),
        Index("ix_review_queue_created_at", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)

    article_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("news_articles.id"), unique=True, nullable=False
    )
    article: Mapped["NewsArticle"] = relationship(
        "NewsArticle", back_populates="review_item"
    )

    status: Mapped[str] = mapped_column(
        String(20), default=ReviewStatus.PENDING, nullable=False, index=True
    )
    reviewer_notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    def __repr__(self) -> str:
        return f"<ReviewQueue id={self.id} status={self.status!r}>"


# ─────────────────────────────────────────────────────────────────────
#  PipelineRun
# ─────────────────────────────────────────────────────────────────────


class PipelineRun(Base):
    """Audit log for each triggered pipeline run."""

    __tablename__ = "pipeline_runs"
    __table_args__ = (
        Index("ix_pipeline_runs_started_at", "started_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    status: Mapped[str] = mapped_column(
        String(20), default=RunStatus.RUNNING, nullable=False, index=True
    )

    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    stats: Mapped[str] = mapped_column(Text, default=_empty_json_obj, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    execution_time_ms: Mapped[float | None] = mapped_column(Float, nullable=True)

    def get_stats(self) -> dict:
        try:
            return json.loads(self.stats)
        except Exception:
            return {}

    def set_stats(self, stats: dict) -> None:
        self.stats = json.dumps(stats)

    def __repr__(self) -> str:
        return f"<PipelineRun id={self.id} status={self.status!r}>"


class SchedulerLog(Base):
    """Persistent scheduler event log for cloud deployments."""

    __tablename__ = "scheduler_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    job_id: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    scheduled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
