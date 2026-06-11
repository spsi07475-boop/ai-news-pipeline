"""
app/main.py
─────────────────────────────────────────────────────────────────────
FastAPI application entry point for the News Automation Pipeline.
"""

import logging
import logging.config
import sys
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, Request, status, HTTPException, Security, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import APIKeyHeader
from fastapi.responses import JSONResponse
import httpx

from app.config import settings
from app.routers import news, pipeline, admin
from app.schemas import HealthResponse
from app.services.scheduler import start_scheduler, shutdown_scheduler
from app.database import get_firestore_client
from app.services.startup import validate_startup
from app.models import NewsArticle
from app.services.wordpress import publish_article_to_wordpress, _get_wp_auth_headers

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="replace")

logging.config.dictConfig(
    {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "standard": {
                "format": "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
                "datefmt": "%Y-%m-%d %H:%M:%S",
            }
        },
        "handlers": {
            "console": {
                "class": "logging.StreamHandler",
                "formatter": "standard",
                "stream": "ext://sys.stdout",
            },
            "file": {
                "class": "logging.handlers.RotatingFileHandler",
                "formatter": "standard",
                "filename": settings.log_path,
                "maxBytes": 5_000_000,
                "backupCount": 3,
                "encoding": "utf-8",
            },
        },
        "root": {
            "level": settings.log_level,
            "handlers": ["console", "file"],
        },
    }
)

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    logger.info("Starting %s (env=%s)…", settings.app_name, settings.app_env)

    if settings.app_env == "production":
        validate_startup()

    start_scheduler()

    yield

    shutdown_scheduler()


app = FastAPI(
    title=settings.app_name,
    version="2.0.0",
    description=(
        "End-to-end news automation pipeline: collect → clean → translate "
        "→ summarise → categorise → admin review → publish."
    ),
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if settings.debug else settings.cors_origin_list,
    allow_credentials=not settings.debug,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(Exception)
async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
    logger.error("Unhandled exception on %s: %s", request.url, exc, exc_info=True)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "Internal server error."},
    )


app.include_router(pipeline.router, prefix="/api/v1")
app.include_router(news.router, prefix="/api/v1")
app.include_router(admin.router, prefix="/api/v1/admin")


@app.get("/health", response_model=HealthResponse, tags=["Health"])
def health_check() -> HealthResponse:
    db_ok = False
    try:
        db = get_firestore_client()
        list(db.collection("health_check").limit(1).stream())
        db_ok = True
    except Exception:
        pass
        
    # Check WP
    wp_ok = False
    if settings.wp_url and settings.wp_username and settings.wp_app_password:
        try:
            resp = httpx.get(f"{settings.wp_url.rstrip('/')}/wp-json/", headers=_get_wp_auth_headers(), timeout=5.0)
            if resp.status_code == 200:
                wp_ok = True
        except Exception as e:
            logger.error(f"WP health check failed: {e}")
            
    status_str = "ok" if (db_ok and (wp_ok or not settings.wp_url)) else "degraded"
    
    return HealthResponse(status=status_str, db_ok=db_ok)


api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

def verify_api_key(api_key: str = Security(api_key_header)) -> str:
    if settings.api_key and api_key != settings.api_key:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid API Key")
    return api_key


@app.post("/test-wordpress", tags=["Test"], dependencies=[Depends(verify_api_key)])
def test_wordpress() -> dict:
    """Test endpoint to verify WordPress publishing is working."""
    if not settings.wp_url:
        raise HTTPException(status_code=500, detail="WordPress environment variables are not configured.")
        
    sample_article = NewsArticle(
        source_id="test",
        url_hash="test",
        original_url="http://example.com",
        raw_title="Test Article from Render Pipeline",
        title_en="Test Article from Render Pipeline",
        content_en="<p>This is a test article generated by the AI News Pipeline to verify WordPress connectivity.</p>",
        summary="This is a short summary of the test article.",
        category="Test Category",
        tags=["Test", "Automation"],
        is_breaking=False
    )
    
    post_url = publish_article_to_wordpress(sample_article)
    if not post_url:
        raise HTTPException(status_code=500, detail="Failed to publish to WordPress. Check backend logs.")
        
    return {
        "status": "success",
        "message": "Test article published successfully.",
        "url": post_url
    }


@app.get("/", include_in_schema=False)
def root() -> dict:
    return {
        "service": settings.app_name,
        "version": "2.0.0",
        "docs": "/docs",
        "health": "/health",
        "admin": "/api/v1/admin",
        "news": "/api/v1/news",
    }
