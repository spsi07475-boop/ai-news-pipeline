"""
app/services/dedup.py
─────────────────────────────────────────────────────────────────────
Deduplication utilities.

Two-level deduplication strategy
─────────────────────────────────
Level 1 – URL-based (exact match)
  url_hash = SHA-256 of the lowercased, stripped URL (without fragment)
  Stored as UNIQUE in RawArticle.url_hash → DB constraint prevents
  inserting the same URL twice across any number of runs.

Level 2 – Content-based (near-duplicate)
  content_fingerprint = SHA-256 of the first 500 chars of cleaned content
  If another PipelineItem with the same fingerprint exists, the new item
  is marked is_near_duplicate = True and skipped (not sent to review).
  This catches re-published stories with slightly different URLs.
"""

import hashlib
import re
from urllib.parse import urldefrag, urlparse, urlunparse

from sqlalchemy.orm import Session

from app.models import ArticleStatus, NewsArticle

# ─────────────────────────────────────────────────────────────────────
#  URL fingerprinting
# ─────────────────────────────────────────────────────────────────────


def _normalize_url(url: str) -> str:
    """
    Normalise a URL before hashing:
      - lowercase scheme + host
      - remove fragment (#anchor)
      - sort query params for consistency
      - strip trailing slashes from path
    """
    url, _ = urldefrag(url.strip())
    parsed = urlparse(url)
    normalised = urlunparse(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            parsed.path.rstrip("/"),
            parsed.params,
            # Sort query string for canonical form
            "&".join(sorted(parsed.query.split("&"))) if parsed.query else "",
            "",  # no fragment
        )
    )
    return normalised


def url_hash(url: str) -> str:
    """Return a 64-character hex SHA-256 of the normalised URL."""
    return hashlib.sha256(_normalize_url(url).encode("utf-8")).hexdigest()


def url_already_seen(db: Session, url: str) -> bool:
    """Return True if a RawArticle with this URL's hash already exists."""
    h = url_hash(url)
    return (
        db.query(NewsArticle.id).filter(NewsArticle.url_hash == h).first() is not None
    )


# ─────────────────────────────────────────────────────────────────────
#  Content fingerprinting
# ─────────────────────────────────────────────────────────────────────


def _normalise_text_for_fp(text: str) -> str:
    """Strip noise and take first 500 chars to build a stable fingerprint."""
    # collapse whitespace, lowercase
    text = re.sub(r"\s+", " ", text).strip().lower()
    return text[:500]


def content_fingerprint(text: str) -> str:
    """Return a 64-character hex SHA-256 of the normalised content snippet."""
    return hashlib.sha256(_normalise_text_for_fp(text).encode("utf-8")).hexdigest()


def content_already_seen(
    db: Session, fingerprint: str, exclude_article_id: int | None = None
) -> bool:
    """
    Return True if a PipelineItem with this fingerprint already exists
    and is NOT itself a near-duplicate (i.e., we only keep one copy).
    """
    query = db.query(NewsArticle.id).filter(
        NewsArticle.content_fingerprint == fingerprint,
        NewsArticle.status.notin_([ArticleStatus.REJECTED, ArticleStatus.FAILED]),
    )
    if exclude_article_id is not None:
        query = query.filter(NewsArticle.id != exclude_article_id)
    return query.first() is not None
