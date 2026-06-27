from datetime import datetime, timezone
import uuid

from app.database import get_db
from app.main import app
from app.config import settings
import app.main as main_module
from app.models import ArticleStatus, NewsArticle, NewsSource, PipelineRun, RunStatus
from app.routers import pipeline as pipeline_router
import app.services.scheduler as scheduler_module
from tests.conftest import DualMock


preview_db = DualMock()


def _save_model(collection: str, model):
    preview_db.collection(collection).document(model.id).set(
        model.model_dump(exclude={"id"})
    )


def _seed_preview_data():
    now = datetime.now(timezone.utc)
    source = NewsSource(
        id="preview-source",
        name="Samaya Patrika Preview",
        domain="preview.local",
        feed_url="https://preview.local/rss",
    )
    _save_model("news_sources", source)

    articles = [
        NewsArticle(
            id="preview-breaking",
            source_id=source.id,
            url_hash="preview-breaking",
            dedup_key="preview-breaking",
            original_url="https://preview.local/breaking",
            raw_title="Preview pipeline is connected",
            title_en="Preview pipeline is connected",
            raw_content="The local backend is serving the mobile app preview.",
            content_en="The local backend is serving the mobile app preview.",
            summary="The mobile app is connected to the local FastAPI backend.",
            category="Technology",
            tags=["preview", "pipeline"],
            image_url="https://images.unsplash.com/photo-1495020689067-958852a7765e?auto=format&fit=crop&w=1200&q=80",
            author="Automation Project",
            is_breaking=True,
            status=ArticleStatus.PUBLISHED.value,
            slug="preview-pipeline-connected",
            priority=1,
            published_at=now,
        ),
        NewsArticle(
            id="preview-latest",
            source_id=source.id,
            url_hash="preview-latest",
            dedup_key="preview-latest",
            original_url="https://preview.local/latest",
            raw_title="Mobile preview link is ready",
            title_en="Mobile preview link is ready",
            raw_content="Open the LAN URL on a phone connected to the same Wi-Fi.",
            content_en="Open the LAN URL on a phone connected to the same Wi-Fi.",
            summary="The preview can be opened from another device on the same network.",
            category="General",
            tags=["mobile", "preview"],
            image_url="https://images.unsplash.com/photo-1516321318423-f06f85e504b3?auto=format&fit=crop&w=1200&q=80",
            author="Automation Project",
            is_breaking=False,
            status=ArticleStatus.PUBLISHED.value,
            slug="mobile-preview-link-ready",
            priority=3,
            published_at=now,
        ),
    ]
    for article in articles:
        _save_model("news_articles", article)


def preview_pipeline_run(db, triggered_by="api"):
    now = datetime.now(timezone.utc)
    run = PipelineRun(
        id=str(uuid.uuid4()),
        status=RunStatus.SUCCESS.value,
        started_at=now,
        finished_at=now,
        execution_time_ms=42.0,
        stats={
            "triggered_by": triggered_by,
            "fetched": 1,
            "published": 1,
            "failed": 0,
            "source_stats": {
                "Samaya Patrika Preview": {
                    "fetched": 1,
                    "failed": 0,
                    "approved": 1,
                }
            },
        },
    )
    _save_model("pipeline_runs", run)

    article = NewsArticle(
        id=f"pipeline-{run.id}",
        source_id="preview-source",
        url_hash=f"pipeline-{run.id}",
        dedup_key=f"pipeline-{run.id}",
        original_url=f"https://preview.local/pipeline/{run.id}",
        raw_title="Pipeline trigger created a preview article",
        title_en="Pipeline trigger created a preview article",
        raw_content="This article was inserted by the preview pipeline trigger.",
        content_en="This article was inserted by the preview pipeline trigger.",
        summary="The admin pipeline trigger reached the backend and updated the feed.",
        category="Technology",
        tags=["admin", "trigger"],
        author="Automation Project",
        is_breaking=False,
        status=ArticleStatus.PUBLISHED.value,
        slug=f"pipeline-trigger-{run.id[:8]}",
        priority=2,
        published_at=now,
    )
    _save_model("news_articles", article)
    return run


_seed_preview_data()
settings.api_key = ""
app.dependency_overrides[get_db] = lambda: preview_db
main_module.get_firestore_client = lambda: preview_db
scheduler_module.get_firestore_client = lambda: preview_db
pipeline_router.run_pipeline = preview_pipeline_run
