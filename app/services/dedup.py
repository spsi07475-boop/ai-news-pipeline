"""
app/services/dedup.py
─────────────────────────────────────────────────────────────────────
Deduplication utilities.
"""

import hashlib
import logging
import re
from urllib.parse import urldefrag, urlparse, urlunparse

from google.cloud import firestore
from app.models import ArticleStatus

logger = logging.getLogger(__name__)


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


# ─────────────────────────────────────────────────────────────────────
#  Semantic Deduplication (Cross-Source)
# ─────────────────────────────────────────────────────────────────────

from datetime import datetime, timedelta, timezone
from app.config import settings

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
    """Clean and tokenize text to a set of significant words, ignoring stopwords."""
    words = re.findall(r"\b[a-z0-9]+\b", text.lower())
    return {w for w in words if w not in STOPWORDS and len(w) > 1}


def jaccard_similarity(set1: set[str], set2: set[str]) -> float:
    """Calculate the Jaccard similarity score between two token sets."""
    if not set1 or not set2:
        return 0.0
    intersection = set1.intersection(set2)
    union = set1.union(set2)
    return len(intersection) / len(union)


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
            # Query recently published articles (limit to 100 to avoid composite index requirements)
            query = (
                articles_ref.where(filter=firestore.FieldFilter("status", "==", ArticleStatus.PUBLISHED.value))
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
            similarity = jaccard_similarity(new_tokens, existing_tokens)
            
            if similarity >= threshold:
                return True, existing_title
                
    except Exception as e:
        logger.error(f"Error checking semantic deduplication: {e}")
        
    return False, None


def batch_check_seen_articles(db: firestore.Client, raw_articles: list[dict]) -> set[str]:
    """
    Given a list of raw articles to process, checks Firestore in batches of 30
    and returns a set of dedup_keys/url_hashes that already exist in the database.
    This reduces Firestore read units by 95%+.
    """
    seen_keys = set()
    if not raw_articles:
        return seen_keys
        
    # Extract all candidate keys
    keys = []
    for raw in raw_articles:
        k = article_dedup_key(raw)
        if k:
            keys.append(k)
            
    # Remove duplicates in our local candidate list
    keys = list(set(keys))
    if not keys:
        return seen_keys
        
    # Firestore 'in' query supports up to 30 elements per query.
    # We chunk keys into groups of 30.
    chunk_size = 30
    articles_ref = db.collection("news_articles")
    
    for i in range(0, len(keys), chunk_size):
        chunk = keys[i : i + chunk_size]
        try:
            # Query 1: check if dedup_key is in the chunk
            docs = articles_ref.where(filter=firestore.FieldFilter("dedup_key", "in", chunk)).stream()
            for doc in docs:
                data = doc.to_dict()
                if data:
                    if "dedup_key" in data:
                        seen_keys.add(data["dedup_key"])
                    if "url_hash" in data:
                        seen_keys.add(data["url_hash"])
                        
            # Query 2: check if url_hash is in the chunk
            docs_url = articles_ref.where(filter=firestore.FieldFilter("url_hash", "in", chunk)).stream()
            for doc in docs_url:
                data = doc.to_dict()
                if data:
                    if "dedup_key" in data:
                        seen_keys.add(data["dedup_key"])
                    if "url_hash" in data:
                        seen_keys.add(data["url_hash"])
        except Exception as e:
            logger.error(f"Error in batch_check_seen_articles: {e}")
            
    return seen_keys

