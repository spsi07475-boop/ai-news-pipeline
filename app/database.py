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
    """Add newer nullable columns when create_all runs against an older DB."""
    inspector = inspect(engine)
    if "news_articles" not in inspector.get_table_names():
        return
    columns = {c["name"] for c in inspector.get_columns("news_articles")}
    statements: list[str] = []
    if "author" not in columns:
        statements.append("ALTER TABLE news_articles ADD COLUMN author VARCHAR(255)")
    if statements:
        with engine.begin() as conn:
            for statement in statements:
                conn.execute(text(statement))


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
