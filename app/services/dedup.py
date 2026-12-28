"""
app/services/dedup.py
─────────────────────────────────────────────────────────────────────
Deduplication utilities.
"""

import hashlib
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urldefrag, urlparse, urlunparse

from google.cloud import firestore
from app.config import settings
from app.models import ArticleStatus

logger = logging.getLogger(__name__)

_ACTIVE_DEDUP_STATUSES = (
    ArticleStatus.DRAFT.value,
    ArticleStatus.PENDING_REVIEW.value,
    ArticleStatus.PUBLISHED.value,
)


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
    if not h:
        return False
    try:
        seen_doc = db.collection("seen_articles").document(h).get()
        if seen_doc.exists:
            _remember_seen_keys({h})
            return True
    except Exception as exc:
        logger.debug("seen_articles lookup failed for url_hash %s: %s", h, exc)

    if _is_seen_articles_backfill_complete(db):
        return False

    docs = list(
        db.collection("news_articles")
        .where(filter=firestore.FieldFilter("url_hash", "==", h))
        .limit(1)
        .stream()
    )
    if docs:
        data = docs[0].to_dict() or {}
        _lazy_record_seen_article(db, h, data.get("url_hash") or h, docs[0].id)
        return True
    return False


def article_already_seen(db: firestore.Client, raw_article: dict) -> bool:
    key = article_dedup_key(raw_article)
    url = (raw_article.get("original_url") or "").strip()
    u_hash = url_hash(url) if url else ""

    candidates = [key]
    if u_hash and u_hash != key:
        candidates.append(u_hash)

    try:
        seen_ref = db.collection("seen_articles")
        if hasattr(db, "get_all") and len(candidates) > 1:
            seen_docs = list(db.get_all([seen_ref.document(c) for c in candidates]))
        else:
            seen_docs = [seen_ref.document(c).get() for c in candidates]
        for seen_doc in seen_docs:
            if seen_doc.exists:
                _remember_seen_keys(set(candidates))
                return True
    except Exception as exc:
        logger.debug("seen_articles lookup failed for key %s: %s", key, exc)

    if _is_seen_articles_backfill_complete(db):
        return False

    docs1 = list(
        db.collection("news_articles")
        .where(filter=firestore.FieldFilter("dedup_key", "==", key))
        .limit(1)
        .stream()
    )
    if docs1:
        data = docs1[0].to_dict() or {}
        _lazy_record_seen_article(db, key, data.get("url_hash") or u_hash, docs1[0].id)
        return True

    lookup_hash = u_hash or key
    docs2 = list(
        db.collection("news_articles")
        .where(filter=firestore.FieldFilter("url_hash", "==", lookup_hash))
        .limit(1)
        .stream()
    )
    if docs2:
        data = docs2[0].to_dict() or {}
        _lazy_record_seen_article(db, data.get("dedup_key") or key, lookup_hash, docs2[0].id)
        return True
    return False


def _normalise_text_for_fp(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip().lower()
    return text[:500]


def content_fingerprint(text: str) -> str:
    return hashlib.sha256(_normalise_text_for_fp(text).encode("utf-8")).hexdigest()


def record_content_fingerprint(
    db: firestore.Client,
    fingerprint: str,
    article_id: str,
    status: str,
) -> None:
    if not fingerprint or fingerprint == content_fingerprint(""):
        return
    db.collection("content_fingerprints").document(fingerprint).set(
        {
            "fingerprint": fingerprint,
            "article_id": article_id,
            "status": status,
            "created_at": datetime.now(timezone.utc),
        }
    )


def content_already_seen(
    db: firestore.Client,
    fingerprint: str,
    exclude_article_id: str | None = None,
    recent_articles: list[dict] | None = None,
) -> bool:
    if recent_articles:
        for item in recent_articles:
            if not item:
                continue
            if item.get("content_fingerprint") != fingerprint:
                continue
            if item.get("status") not in _ACTIVE_DEDUP_STATUSES:
                continue
            item_id = item.get("id")
            if exclude_article_id is not None and item_id == exclude_article_id:
                continue
            return True

    try:
        fp_doc = db.collection("content_fingerprints").document(fingerprint).get()
        if fp_doc.exists:
            data = fp_doc.to_dict() or {}
            if data.get("status") in _ACTIVE_DEDUP_STATUSES:
                if exclude_article_id is None or data.get("article_id") != exclude_article_id:
                    return True
            return False
    except Exception as exc:
        logger.debug("content_fingerprints lookup failed for %s: %s", fingerprint, exc)

    if _is_seen_articles_backfill_complete(db):
        return False

    docs = list(
        db.collection("news_articles")
        .where(filter=firestore.FieldFilter("content_fingerprint", "==", fingerprint))
        .where(filter=firestore.FieldFilter("status", "in", list(_ACTIVE_DEDUP_STATUSES)))
        .limit(2 if exclude_article_id is not None else 1)
        .stream()
    )

    for doc in docs:
        if exclude_article_id is None or doc.id != exclude_article_id:
            data = doc.to_dict() or {}
            try:
                record_content_fingerprint(
                    db,
                    fingerprint,
                    doc.id,
                    data.get("status", ArticleStatus.PUBLISHED.value),
                )
            except Exception:
                pass
            return True
    return False


# ─────────────────────────────────────────────────────────────────────
#  Semantic Deduplication (Cross-Source)
# ─────────────────────────────────────────────────────────────────────

STOPWORDS = {
    "a", "about", "above", "after", "again", "against", "all", "am", "an", "and", "any", "are", "arent", "as", "at",
    "be", "because", "been", "before", "being", "below", "between", "both", "but", "by", "cant", "cannot", "could",
    "did", "didnt", "do", "does", "doesnt", "doing", "dont", "down", "during", "each", "few", "for", "from", 
    "further", "had", "hadnt", "has", "hasnt", "have", "havent", "having", "he", "hed", "hell", "hes", "her", 
    "here", "heres", "hers", "herself", "him", "himself", "his", "how", "hows", "i", "id", "ill", "im", "ive", 
    "if", "in", "into", "is", "isnt", "it", "its", "itself", "lets", "me", "more", "most", "mustnt", "my", 
    "myself", "no", "nor", "not", "of", "off", "on", "once", "only", "or", "other", "ought", "our", "ours", 
    "ourselves", "out", "over", "own", "same", "shant", "she", "shed", "shell", "shes", "should", "shouldnt", 
    "so", "some", "such", "than", "that", "thats", "the", "their", "theirs", "them", "themselves", "then", 
    "there", "theres", "these", "they", "theyd", "theyll", "theyre", "theyve", "this", "those", "through", 
    "to", "too", "under", "until", "up", "very", "was", "wasnt", "we", "wed", "well", "were", "weve", "werent", 
    "what", "whats", "when", "whens", "where", "wheres", "which", "while", "who", "whos", "whom", "why", "whys", 
    "with", "wont", "would", "wouldnt", "you", "youd", "youll", "youre", "youve", "your", "yours", "yourself", 
    "yourselves"
}


def tokenize(text: str) -> set[str]:
    """Clean and tokenize English and Kannada text into significant words."""
    words = re.findall(r"[a-z0-9\u0c80-\u0cff]+", (text or "").lower())
    return {w for w in words if w not in STOPWORDS and len(w) > 1}


def jaccard_similarity(set1: set[str], set2: set[str]) -> float:
    """Calculate the Jaccard similarity score between two token sets."""
    if not set1 or not set2:
        return 0.0
    intersection = set1.intersection(set2)
    union = set1.union(set2)
    return len(intersection) / len(union)


def _headlines_match(tokens1: set[str], tokens2: set[str], threshold: float) -> bool:
    """Return True if two headline token sets represent the same story."""
    if not tokens1 or not tokens2:
        return False
    if jaccard_similarity(tokens1, tokens2) >= threshold:
        return True
    overlap = len(tokens1.intersection(tokens2))
    smaller = min(len(tokens1), len(tokens2))
    # Catch cases where one site adds extra words/attribution to the same headline.
    return smaller >= 4 and (overlap / smaller) >= 0.75


def deduplicate_articles(articles: list, threshold: float | None = None) -> list:
    """Remove exact duplicates and cross-source near-duplicate stories, preserving order."""
    if not articles:
        return []
    if threshold is None:
        threshold = settings.semantic_dedup_threshold

    kept: list = []
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    seen_entries: list[tuple[str, set[str]]] = []

    for article in articles:
        orig_url = (getattr(article, "original_url", None) or "").strip()
        norm_url = _normalize_url(orig_url) if orig_url else ""
        if norm_url and norm_url in seen_urls:
            continue

        title = (
            getattr(article, "title_en", None)
            or getattr(article, "title_kn", None)
            or getattr(article, "raw_title", None)
            or ""
        )
        norm_title = _normalise_text_for_fp(title)
        if norm_title and norm_title in seen_titles:
            continue

        source_id = str(getattr(article, "source_id", "") or "")
        tokens = tokenize(title)
        if tokens and any(
            existing_source != source_id and _headlines_match(tokens, existing_tokens, threshold)
            for existing_source, existing_tokens in seen_entries
        ):
            continue

        if norm_url:
            seen_urls.add(norm_url)
        if norm_title:
            seen_titles.add(norm_title)
        if tokens:
            seen_entries.append((source_id, tokens))
        kept.append(article)

    return kept


def check_semantic_duplicate(
    db: firestore.Client,
    title_en: str,
    threshold: float | None = None,
    hours_lookback: int = 24,
    existing_articles: list[dict] | None = None,
) -> tuple[bool, str | None]:
    """
    Check if the article title is semantically similar to any article published
    in the last `hours_lookback` hours.
    Returns (is_duplicate, matching_article_title).
    """
    if not title_en or len(title_en.strip()) < 10:
        return False, None

    new_tokens = tokenize(title_en)
    if not new_tokens:
        return False, None

    if threshold is None:
        threshold = settings.semantic_dedup_threshold

    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours_lookback)
    
    try:
        if existing_articles is not None:
            recent_articles = existing_articles
        else:
            articles_ref = db.collection("news_articles")
            query = (
                articles_ref.where(filter=firestore.FieldFilter("status", "==", ArticleStatus.PUBLISHED.value))
                .order_by("published_at", direction=firestore.Query.DESCENDING)
                .limit(100)
            )
            recent_articles = [doc.to_dict() for doc in query.stream()]
        
        for data in recent_articles:
            if not data:
                continue
            
            pub_at = data.get("published_at")
            if not pub_at:
                continue
                
            if isinstance(pub_at, str):
                try:
                    pub_at = datetime.fromisoformat(pub_at.replace("Z", "+00:00"))
                except ValueError:
                    continue

            if pub_at.tzinfo is None:
                pub_at = pub_at.replace(tzinfo=timezone.utc)
                
            if pub_at < cutoff:
                continue
                
            existing_title = data.get("title_en") or data.get("raw_title") or ""
            if not existing_title:
                continue
                
            existing_tokens = tokenize(existing_title)
            if _headlines_match(new_tokens, existing_tokens, threshold):
                return True, existing_title
                
    except Exception as e:
        logger.error(f"Error checking semantic deduplication: {e}")
        
    return False, None


_SEEN_KEYS_MEMORY_LIMIT = 5000
_known_seen_keys: set[str] = set()
_BACKFILL_MARKER_TTL_SECONDS = 300.0
_backfill_marker_cache: dict[int, tuple[bool, float]] = {}


def clear_seen_keys_cache() -> None:
    """Clear in-memory seen keys and backfill marker caches (useful in tests)."""
    _known_seen_keys.clear()
    _backfill_marker_cache.clear()


def _remember_seen_keys(keys: set[str] | list[str]) -> None:
    clean = {k for k in keys if k}
    if not clean:
        return
    if len(_known_seen_keys) >= _SEEN_KEYS_MEMORY_LIMIT:
        _known_seen_keys.clear()
    _known_seen_keys.update(clean)


def remember_seen_keys(keys: set[str] | list[str]) -> None:
    """Public helper to pre-seed confirmed-seen dedup keys in memory."""
    _remember_seen_keys(keys)


def _is_seen_articles_backfill_complete(db: firestore.Client) -> bool:
    """Check system_state/seen_articles_backfill with a short TTL cache."""
    cache_key = id(db)
    now = time.monotonic()
    cached = _backfill_marker_cache.get(cache_key)
    if cached is not None:
        completed, expires_at = cached
        if now < expires_at:
            return completed

    completed = False
    try:
        marker = db.collection("system_state").document("seen_articles_backfill").get()
        if marker.exists:
            completed = bool((marker.to_dict() or {}).get("completed"))
    except Exception as exc:
        logger.debug("Failed to check seen_articles_backfill marker: %s", exc)
        return False

    _backfill_marker_cache[cache_key] = (completed, now + _BACKFILL_MARKER_TTL_SECONDS)
    return completed


def record_seen_article(
    db: firestore.Client,
    dedup_key: str,
    url_hash_val: str | None = None,
    article_id: str | None = None,
) -> None:
    """Persist direct lookup doc(s) in seen_articles and remember keys in memory."""
    now = datetime.now(timezone.utc)
    seen_ref = db.collection("seen_articles")
    to_remember: set[str] = set()

    if dedup_key:
        seen_ref.document(dedup_key).set(
            {
                "dedup_key": dedup_key,
                "url_hash": url_hash_val or dedup_key,
                "article_id": article_id,
                "created_at": now,
            }
        )
        to_remember.add(dedup_key)

    if url_hash_val and url_hash_val != dedup_key:
        seen_ref.document(url_hash_val).set(
            {
                "dedup_key": dedup_key or url_hash_val,
                "url_hash": url_hash_val,
                "article_id": article_id,
                "created_at": now,
            }
        )
        to_remember.add(url_hash_val)

    _remember_seen_keys(to_remember)


def _lazy_record_seen_article(
    db: firestore.Client,
    dedup_key: str,
    url_hash_val: str | None = None,
    article_id: str | None = None,
) -> None:
    try:
        record_seen_article(db, dedup_key, url_hash_val, article_id)
    except Exception as exc:
        logger.debug("Lazy seen_articles backfill skipped for %s: %s", dedup_key, exc)
        _remember_seen_keys({k for k in (dedup_key, url_hash_val) if k})


def batch_check_seen_articles(db: firestore.Client, raw_articles: list[dict]) -> set[str]:
    """
    Check candidate raw articles against:
    1. In-memory `_known_seen_keys` cache (0 reads)
    2. Direct `seen_articles/{key}` point lookups via `db.get_all` (0 index scans)
    3. Gated legacy fallback on `news_articles` (only when backfill marker is not completed),
       lazily writing matched keys into `seen_articles`.
    """
    seen_keys: set[str] = set()
    if not raw_articles:
        return seen_keys

    keys: list[str] = []
    key_to_url_hash: dict[str, str] = {}
    for raw in raw_articles:
        k = article_dedup_key(raw)
        if k:
            keys.append(k)
            url = (raw.get("original_url") or "").strip()
            key_to_url_hash[k] = url_hash(url) if url else ""

    unique_keys = list(dict.fromkeys(keys))
    if not unique_keys:
        return seen_keys

    keys_to_query: list[str] = []
    for k in unique_keys:
        if k in _known_seen_keys:
            seen_keys.add(k)
        else:
            keys_to_query.append(k)

    if not keys_to_query:
        return seen_keys

    newly_confirmed: set[str] = set()
    seen_ref = db.collection("seen_articles")

    # Primary check: direct document lookups in batches of 100
    get_all_chunk_size = 100
    for i in range(0, len(keys_to_query), get_all_chunk_size):
        chunk = keys_to_query[i : i + get_all_chunk_size]
        refs = [seen_ref.document(k) for k in chunk]
        try:
            docs = db.get_all(refs) if hasattr(db, "get_all") else [r.get() for r in refs]
            for doc in docs:
                if not doc.exists:
                    continue
                seen_keys.add(doc.id)
                newly_confirmed.add(doc.id)
                data = doc.to_dict() or {}
                if data.get("dedup_key"):
                    seen_keys.add(data["dedup_key"])
                    newly_confirmed.add(data["dedup_key"])
                if data.get("url_hash"):
                    seen_keys.add(data["url_hash"])
                    newly_confirmed.add(data["url_hash"])
        except Exception as exc:
            logger.error("Error querying seen_articles in batch_check_seen_articles: %s", exc)

    remaining_keys = [k for k in keys_to_query if k not in seen_keys]
    if remaining_keys and not _is_seen_articles_backfill_complete(db):
        chunk_size = 30
        articles_ref = db.collection("news_articles")
        for i in range(0, len(remaining_keys), chunk_size):
            chunk = remaining_keys[i : i + chunk_size]
            try:
                docs = articles_ref.where(filter=firestore.FieldFilter("dedup_key", "in", chunk)).stream()
                for doc in docs:
                    data = doc.to_dict() or {}
                    d_key = data.get("dedup_key") or ""
                    u_h = data.get("url_hash") or ""
                    if d_key:
                        seen_keys.add(d_key)
                        newly_confirmed.add(d_key)
                    if u_h:
                        seen_keys.add(u_h)
                        newly_confirmed.add(u_h)
                    _lazy_record_seen_article(db, d_key or u_h, u_h, doc.id)

                unmatched = [
                    k for k in chunk
                    if k not in seen_keys and (not key_to_url_hash.get(k) or key_to_url_hash.get(k) == k)
                ]
                if unmatched:
                    docs_url = articles_ref.where(filter=firestore.FieldFilter("url_hash", "in", unmatched)).stream()
                    for doc in docs_url:
                        data = doc.to_dict() or {}
                        d_key = data.get("dedup_key") or ""
                        u_h = data.get("url_hash") or ""
                        if d_key:
                            seen_keys.add(d_key)
                            newly_confirmed.add(d_key)
                        if u_h:
                            seen_keys.add(u_h)
                            newly_confirmed.add(u_h)
                        _lazy_record_seen_article(db, d_key or u_h, u_h, doc.id)
            except Exception as exc:
                logger.error("Error in batch_check_seen_articles legacy fallback: %s", exc)

    if newly_confirmed:
        _remember_seen_keys(newly_confirmed)

    return seen_keys

