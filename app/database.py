"""
app/database.py
─────────────────────────────────────────────────────────────────────
SQLAlchemy engine / session setup and Base declaration.

Usage
-----
    from app.database import get_db, Base

    # In a FastAPI route:
    def my_route(db: Session = Depends(get_db)):
        ...

    # On startup:
    from app.database import init_db
    init_db()          # creates all tables that don't yet exist
"""

import logging
from typing import Generator

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings

logger = logging.getLogger(__name__)

# ── Engine ─────────────────────────────────────────────────────────
def _normalize_database_url(url: str) -> str:
    if url.startswith("postgres://"):
        return "postgresql+psycopg2://" + url.removeprefix("postgres://")
    if url.startswith("postgresql://") and "+psycopg" not in url:
        return "postgresql+psycopg2://" + url.removeprefix("postgresql://")
    return url


database_url = _normalize_database_url(settings.database_url)

_connect_args = {}
if database_url.startswith("sqlite"):
    _connect_args = {"check_same_thread": False}

engine = create_engine(
    database_url,
    connect_args=_connect_args,
    pool_pre_ping=True,
    echo=settings.debug,  # log raw SQL when debug=True
)

# Enable WAL mode for SQLite (better concurrent read performance)
if database_url.startswith("sqlite"):

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()


# ── Session factory ────────────────────────────────────────────────
SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine,
)


# ── Declarative base ───────────────────────────────────────────────
class Base(DeclarativeBase):
    pass


# ── Helpers ────────────────────────────────────────────────────────
def init_db() -> None:
    """Create all tables defined via ORM models (idempotent)."""
    # Import models here so they are registered on Base.metadata
    from app import models  # noqa: F401  (side-effect import)

    Base.metadata.create_all(bind=engine)
    _ensure_lightweight_columns()
    logger.info("Database initialised at: %s", database_url)


def _ensure_lightweight_columns() -> None:
    """Add newer nullable columns and indexes when create_all runs against an older DB."""
    inspector = inspect(engine)
    table_names = set(inspector.get_table_names())
    if "news_articles" not in table_names:
        return
    columns = {c["name"] for c in inspector.get_columns("news_articles")}
    statements: list[str] = []
    if "author" not in columns:
        statements.append("ALTER TABLE news_articles ADD COLUMN author VARCHAR(255)")
    if "dedup_key" not in columns:
        statements.append("ALTER TABLE news_articles ADD COLUMN dedup_key VARCHAR(64)")

    index_statements = [
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_news_articles_dedup_key ON news_articles (dedup_key)",
        "CREATE INDEX IF NOT EXISTS ix_news_articles_created_at ON news_articles (created_at)",
        "CREATE INDEX IF NOT EXISTS ix_news_articles_category_status_published ON news_articles (category, status, published_at)",
        "CREATE INDEX IF NOT EXISTS ix_news_articles_status_created_at ON news_articles (status, created_at)",
        "CREATE INDEX IF NOT EXISTS ix_news_articles_source_id ON news_articles (source_id)",
    ]
    if "review_queue" in table_names:
        index_statements.extend(
            [
                "CREATE INDEX IF NOT EXISTS ix_review_queue_article_id ON review_queue (article_id)",
                "CREATE INDEX IF NOT EXISTS ix_review_queue_created_at ON review_queue (created_at)",
            ]
        )
    if "pipeline_runs" in table_names:
        index_statements.append(
            "CREATE INDEX IF NOT EXISTS ix_pipeline_runs_started_at ON pipeline_runs (started_at)"
        )
    if "news_sources" in table_names:
        index_statements.append(
            "CREATE INDEX IF NOT EXISTS ix_news_sources_name ON news_sources (name)"
        )

    with engine.begin() as conn:
        for statement in statements:
            conn.execute(text(statement))
        for statement in index_statements:
            try:
                conn.execute(text(statement))
            except Exception as exc:
                logger.warning("Could not apply index statement %r: %s", statement, exc)


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency that yields a DB session and guarantees cleanup."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def ping_db() -> bool:
    """Return True if the database is reachable (used by health endpoint)."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception as exc:  # pragma: no cover
        logger.error("Database ping failed: %s", exc)
        return False
