"""
app/main.py
─────────────────────────────────────────────────────────────────────
FastAPI application entry point for the News Automation Pipeline.
"""

import logging
import logging.config
import sys
from time import time
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, Request, status, HTTPException, Security, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.security import APIKeyHeader
from fastapi.responses import JSONResponse
import httpx

from app.config import settings
from app.routers import news, pipeline, admin, admin_auth, notification
from app.schemas import HealthResponse
from app.services.scheduler import start_scheduler, shutdown_scheduler
from app.database import MockFirestoreClient, get_database_runtime_status, get_firestore_client, query_to_list_with_timeout
from app.services.startup import validate_startup
from app.models import NewsArticle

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
        "End-to-end news automation pipeline: collect → clean → preserve language "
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
app.add_middleware(GZipMiddleware, minimum_size=700)


@app.exception_handler(Exception)
async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
    logger.error("Unhandled exception on %s: %s", request.url, exc, exc_info=True)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "Internal server error."},
    )


app.include_router(pipeline.router, prefix="/api/v1")
app.include_router(news.router, prefix="/api/v1")
app.include_router(admin_auth.router, prefix="/api/v1")
app.include_router(admin_auth.users_router, prefix="/api/v1")
app.include_router(admin.router, prefix="/api/v1/admin")
app.include_router(notification.router, prefix="/api/v1/notifications")

_health_cache: tuple[float, HealthResponse] | None = None


@app.api_route("/health", methods=["GET", "HEAD"], response_model=HealthResponse, tags=["Health"])
def health_check() -> HealthResponse:
    global _health_cache
    if _health_cache:
        cached_at, cached = _health_cache
        if time() - cached_at <= max(settings.firestore_health_cache_seconds, 0):
            return cached

    db_ok = False
    warning = None
    try:
        db = get_firestore_client()
        if isinstance(db, MockFirestoreClient):
            warning = "Using local mock database fallback; real Firestore is unavailable."
        else:
            query_to_list_with_timeout(db.collection("health_check").limit(1))
            db_ok = True
    except Exception as exc:
        warning = str(exc)
        
    status_str = "ok" if db_ok else "degraded"
    runtime = get_database_runtime_status()

    response = HealthResponse(
        status=status_str,
        db_ok=db_ok,
        db_mode=runtime["mode"],
        warning=warning or runtime["last_error"],
    )
    _health_cache = (time(), response)
    return response


@app.api_route("/live", methods=["GET", "HEAD"], tags=["Health"])
def live_check() -> dict:
    return {"status": "ok", "version": "2.0.0"}


api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

def verify_api_key(api_key: str = Security(api_key_header)) -> str:
    if settings.api_key and api_key != settings.api_key:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid API Key")
    return api_key


@app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
def root() -> dict:
    return {
        "service": settings.app_name,
        "version": "2.0.0",
        "docs": "/docs",
        "health": "/health",
        "live": "/live",
        "admin": "/api/v1/admin",
        "news": "/api/v1/news",
    }
