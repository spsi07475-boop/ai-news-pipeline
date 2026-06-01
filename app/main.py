"""
app/main.py
─────────────────────────────────────────────────────────────────────
FastAPI application entry point for the News Automation Pipeline.

Startup sequence
----------------
1. Configure rotating file + console logging.
2. Initialise the database (create all tables idempotently).
3. Register all routers under /api/v1.
4. Start APScheduler for periodic pipeline runs.
5. Expose /health for uptime checks.
"""

import logging
import logging.config
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import settings
from app.database import SessionLocal, init_db, ping_db
from app.routers import news, pipeline, admin
from app.schemas import HealthResponse
from app.services.scheduler import start_scheduler, shutdown_scheduler
from app.services.startup import validate_startup

# ─────────────────────────────────────────────────────────────────────
#  Logging
# ─────────────────────────────────────────────────────────────────────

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
        "loggers": {
            "sqlalchemy.engine": {
                "level": "DEBUG" if settings.debug else "WARNING",
                "propagate": True,
            },
        },
    }
)

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────
#  Scheduler
# ─────────────────────────────────────────────────────────────────────




# ─────────────────────────────────────────────────────────────────────
#  Lifespan
# ─────────────────────────────────────────────────────────────────────


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    logger.info("Starting %s (env=%s)…", settings.app_name, settings.app_env)

    # 1. Run production startup validations
    validate_startup()

    # 2. Database migrations and initialisation
    init_db()

    # 3. Periodically run scheduler if enabled
    start_scheduler()

    yield

    shutdown_scheduler()


# ─────────────────────────────────────────────────────────────────────
#  Application
# ─────────────────────────────────────────────────────────────────────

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

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if settings.debug else [],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# Global error handler
@app.exception_handler(Exception)
async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
    logger.error("Unhandled exception on %s: %s", request.url, exc, exc_info=True)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "Internal server error."},
    )


# Routers
app.include_router(pipeline.router, prefix="/api/v1")
app.include_router(news.router, prefix="/api/v1")
app.include_router(news.router)
app.include_router(admin.router, prefix="/api/v1/admin")


# ─────────────────────────────────────────────────────────────────────
#  Health
# ─────────────────────────────────────────────────────────────────────


@app.get("/health", response_model=HealthResponse, tags=["Health"])
def health_check() -> HealthResponse:
    """Database connectivity + service health check."""
    ok = ping_db()
    return HealthResponse(status="ok" if ok else "degraded", db_ok=ok)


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
