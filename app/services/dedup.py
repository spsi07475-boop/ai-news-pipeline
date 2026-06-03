"""
app/services/dedup.py
─────────────────────────────────────────────────────────────────────
Deduplication utilities.
"""

import hashlib
import re
from urllib.parse import urldefrag, urlparse, urlunparse

from google.cloud import firestore
from app.models import ArticleStatus


def _normalize_url(url: str) -> str:
    url, _ = urldefrag(url.strip())
    parsed = urlparse(url)
    normalised = urlunparse(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            parsed.path.rstrip("/"),
            parsed.params,
            "&".join(sorted(parsed.query.split("&"))) if parsed.query else "",
            "",
        )
    )
    return normalised


def url_hash(url: str) -> str:
    return hashlib.sha256(_normalize_url(url).encode("utf-8")).hexdigest()


def source_title_hash(source_id: str, title: str) -> str:
    normalised_title = _normalise_text_for_fp(title)
    raw = f"{source_id}:{normalised_title}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def article_dedup_key(raw_article: dict) -> str:
    url = (raw_article.get("original_url") or "").strip()
    if url:
        return url_hash(url)
    return source_title_hash(
        raw_article.get("source_id", ""),
        raw_article.get("raw_title") or raw_article.get("title") or "",
    )


def url_already_seen(db: firestore.Client, url: str) -> bool:
    h = url_hash(url)
    docs = list(db.collection("news_articles").where(filter=firestore.FieldFilter("url_hash", "==", h)).limit(1).stream())
    return len(docs) > 0


def article_already_seen(db: firestore.Client, raw_article: dict) -> bool:
    key = article_dedup_key(raw_article)
    docs1 = list(db.collection("news_articles").where(filter=firestore.FieldFilter("dedup_key", "==", key)).limit(1).stream())
    if docs1:
        return True
    docs2 = list(db.collection("news_articles").where(filter=firestore.FieldFilter("url_hash", "==", key)).limit(1).stream())
    return len(docs2) > 0


def _normalise_text_for_fp(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip().lower()
    return text[:500]


def content_fingerprint(text: str) -> str:
    return hashlib.sha256(_normalise_text_for_fp(text).encode("utf-8")).hexdigest()


def content_already_seen(
    db: firestore.Client, fingerprint: str, exclude_article_id: str | None = None
) -> bool:
    docs = list(db.collection("news_articles")
                .where(filter=firestore.FieldFilter("content_fingerprint", "==", fingerprint))
                .where(filter=firestore.FieldFilter("status", "in", [ArticleStatus.DRAFT.value, ArticleStatus.PENDING_REVIEW.value, ArticleStatus.PUBLISHED.value]))
                .stream())
    
    for doc in docs:
        if exclude_article_id is None or doc.id != exclude_article_id:
            return True
    return False
