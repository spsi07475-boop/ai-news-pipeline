"""
app/services/collector.py
─────────────────────────────────────────────────────────────────────
News collector – fetches RSS/Atom feeds from NewsSource DB entries.
"""

import ipaddress
import logging
import re
import socket
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urljoin, urlparse

import feedparser
import httpx
from google.cloud import firestore

from app.config import settings
from app.models import NewsSource
from app.services.firestore_utils import model_from_doc
from app.services.monitoring import (
    BACKOFF_BASE_MINUTES,
    BACKOFF_MAX_EXPONENT,
    MAX_CONSECUTIVE_FAILURES,
    auto_disable_if_needed,
    record_source_failure,
    record_source_success,
)
from app.services.translator import detect_language

logger = logging.getLogger(__name__)

DEPRECATED_FEED_URLS: frozenset[str] = frozenset(
    {
        "https://kannada.oneindia.com/rss/feeds/kannada-news-fb.xml",
        "https://www.udayavani.com/feed",
        "https://newskarnataka.com/feed/",
    }
)

DEFAULT_FEEDS = [
    # ── Kannada News ───────────────────────────────────────────────
    {
        "name": "Prajavani",
        "domain": "prajavani.net",
        "feed_url": "https://www.prajavani.net/stories.rss",
    },
    {
        "name": "Suvarna News",
        "domain": "kannada.asianetnews.com",
        "feed_url": "https://kannada.asianetnews.com/rss",
    },
    {
        "name": "TV9 Kannada",
        "domain": "tv9kannada.com",
        "feed_url": "https://tv9kannada.com/feed",
    },
    {
        "name": "TV9 Kannada Udupi",
        "domain": "tv9kannada.com",
        "feed_url": "https://tv9kannada.com/state/udupi/feed",
    },
    {
        "name": "TV9 Kannada Dakshina Kannada",
        "domain": "tv9kannada.com",
        "feed_url": "https://tv9kannada.com/state/dakshina-kannada/feed",
    },
    {
        "name": "Public TV",
        "domain": "publictv.in",
        "feed_url": "https://publictv.in/feed/",
    },
    # ── Mangaluru & Udupi Local (English) ──────────────────────────
    {
        "name": "The Hindu Mangaluru",
        "domain": "thehindu.com",
        "feed_url": "https://www.thehindu.com/news/cities/Mangalore/feeder/default.rss",
    },
    {
        "name": "CoastalDigest",
        "domain": "coastaldigest.com",
        "feed_url": "https://www.coastaldigest.com/rss.xml",
    },
    {
        "name": "Mangalorean",
        "domain": "mangalorean.com",
        "feed_url": "https://www.mangalorean.com/feed/",
    },
    # ── Karnataka & National (English) ─────────────────────────────
    {
        "name": "The Hindu Karnataka",
        "domain": "thehindu.com",
        "feed_url": "https://www.thehindu.com/news/national/karnataka/feeder/default.rss",
    },
    {
        "name": "Deccan Herald",
        "domain": "deccanherald.com",
        "feed_url": "https://www.deccanherald.com/stories.rss",
    },
    {
        "name": "The Hindu",
        "domain": "thehindu.com",
        "feed_url": "https://www.thehindu.com/news/national/feeder/default.rss",
    },
    {
        "name": "Times of India",
        "domain": "timesofindia.indiatimes.com",
        "feed_url": "https://timesofindia.indiatimes.com/rssfeedstopstories.cms",
    },
]


def seed_sources_if_empty(
    db: firestore.Client,
    existing_docs: list | None = None,
) -> list[NewsSource]:
    sources_ref = db.collection("news_sources")
    docs = list(sources_ref.stream()) if existing_docs is None else list(existing_docs)

    existing_feeds: set[str] = set()
    for doc in docs:
        data = doc.to_dict() or {}
        feed_url = data.get("feed_url")
        if feed_url:
            existing_feeds.add(feed_url)
            if feed_url in DEPRECATED_FEED_URLS and data.get("is_active", True):
                reason = "Deprecated/removed RSS feed (403/410)"
                sources_ref.document(doc.id).update(
                    {
                        "is_active": False,
                        "last_failure_reason": reason,
                    }
                )
                logger.info(
                    "[SOURCE DISABLED] Auto-disabled deprecated feed %s (%s)",
                    data.get("name", doc.id),
                    feed_url,
                )

    missing_feeds = [
        source
        for source in DEFAULT_FEEDS
        if source["feed_url"] not in existing_feeds
    ]
    created_sources: list[NewsSource] = []
    if missing_feeds:
        logger.info("Adding %d missing default NewsSource(s)...", len(missing_feeds))
        for source_data in missing_feeds:
            doc_ref = sources_ref.document()
            source = NewsSource(
                id=doc_ref.id,
                name=source_data["name"],
                domain=source_data["domain"],
                feed_url=source_data["feed_url"],
            )
            doc_ref.set(source.model_dump(exclude={"id"}))
            created_sources.append(source)
    return created_sources


def _parse_published(entry: Any) -> datetime | None:
    try:
        if entry.get("published_parsed"):
            import calendar
            ts = calendar.timegm(entry.published_parsed)
            return datetime.fromtimestamp(ts, tz=timezone.utc)
    except Exception:
        pass
    return None


def _extract_content(entry: Any) -> str:
    if entry.get("content"):
        return entry["content"][0].get("value", "")
    return entry.get("summary", "") or entry.get("description", "") or ""


_MAX_FEED_BYTES = 5 * 1024 * 1024
_MAX_FEED_REDIRECTS = 5


def _safe_http_url(raw: str | None) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    trimmed = raw.strip()
    if not trimmed:
        return None
    try:
        parsed = urlparse(trimmed)
    except Exception:
        return None
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return None
    return trimmed


def _is_public_feed_url(raw: str) -> bool:
    try:
        parsed = urlparse(raw)
    except Exception:
        return False
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host in ("localhost",) or host.endswith(".local"):
        return False
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror:
        # Allow feed fetch to raise the normal network error
        return True
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
        except ValueError:
            return False
    return True


def _extract_image(entry: Any, content: str) -> str | None:
    if "media_content" in entry and len(entry["media_content"]) > 0:
        return _safe_http_url(entry["media_content"][0].get("url"))
    if "media_thumbnail" in entry and len(entry["media_thumbnail"]) > 0:
        return _safe_http_url(entry["media_thumbnail"][0].get("url"))
    if "enclosures" in entry:
        for enc in entry.enclosures:
            if enc.get("type", "").startswith("image/"):
                return _safe_http_url(enc.get("href"))
    img_match = re.search(r'<img[^>]+src="([^">]+)"', content)
    if img_match:
        return _safe_http_url(img_match.group(1))
    return None


def _extract_http_status(error: str | None) -> int | None:
    if not error:
        return None
    match = re.search(r"\bHTTP\s+(\d{3})\b", error)
    if match:
        return int(match.group(1))
    return None


def _should_fetch(source: NewsSource) -> bool:
    if not source.is_active:
        return False
    if source.consecutive_failures > 0:
        backoff_anchor = source.last_failure_at or source.last_fetched
        if backoff_anchor:
            backoff_minutes = BACKOFF_BASE_MINUTES * (
                2 ** (min(source.consecutive_failures - 1, BACKOFF_MAX_EXPONENT))
            )
            reason = source.last_failure_reason or ""
            if "HTTP 401" in reason or "HTTP 403" in reason or "[SOURCE BLOCKED]" in reason:
                backoff_minutes = max(backoff_minutes, 12 * 60)
            anchor_aware = (
                backoff_anchor.replace(tzinfo=timezone.utc)
                if backoff_anchor.tzinfo is None
                else backoff_anchor
            )
            retry_after = anchor_aware + timedelta(minutes=backoff_minutes)
            if datetime.now(timezone.utc) < retry_after:
                return False
    return True


def _fetch_feed(source: NewsSource) -> tuple[list[dict], str | None]:
    current_url = _safe_http_url(source.feed_url)
    if not current_url:
        return [], f"Invalid feed URL scheme for {source.feed_url}"

    raw_bytes = bytearray()
    try:
        for _hop in range(_MAX_FEED_REDIRECTS + 1):
            if not _is_public_feed_url(current_url):
                return [], f"Blocked non-public feed URL for {source.name}"
            with httpx.stream(
                "GET",
                current_url,
                timeout=15,
                follow_redirects=False,
                headers={"User-Agent": "SamayaPatrikaBot/2.0 (+https://samayapatrika.app)"},
            ) as resp:
                if resp.status_code in (301, 302, 303, 307, 308):
                    location = resp.headers.get("location")
                    if not location:
                        return [], f"Redirect missing Location for {source.feed_url}"
                    next_url = _safe_http_url(urljoin(current_url, location))
                    if not next_url:
                        return [], f"Invalid redirect URL scheme for {source.feed_url}"
                    current_url = next_url
                    continue
                resp.raise_for_status()
                raw_bytes.clear()
                for chunk in resp.iter_bytes(chunk_size=16 * 1024):
                    raw_bytes.extend(chunk)
                    if len(raw_bytes) > _MAX_FEED_BYTES:
                        return [], f"Feed response exceeded {_MAX_FEED_BYTES} bytes for {source.feed_url}"
                break
        else:
            return [], f"Too many redirects fetching {source.feed_url}"
    except httpx.HTTPStatusError as exc:
        status_code = exc.response.status_code
        if status_code in (401, 403):
            logger.warning(
                "[SOURCE BLOCKED] %s (%s) returned HTTP %d",
                source.name,
                source.feed_url,
                status_code,
            )
        reason = f"HTTP {status_code} fetching {source.feed_url}: {exc}"
        return [], reason
    except Exception as exc:
        reason = f"Error fetching {source.feed_url}: {exc}"
        return [], reason

    try:
        feed = feedparser.parse(bytes(raw_bytes))
    except Exception as exc:
        reason = f"Feed parse error for {source.feed_url}: {exc}"
        return [], reason

    if not feed.entries:
        return [], None

    articles: list[dict] = []
    for entry in feed.entries[: settings.max_articles_per_source]:
        url = _safe_http_url(entry.get("link", ""))
        if not url:
            continue

        raw_title = (entry.get("title") or "Untitled").strip()
        raw_content = _extract_content(entry).strip()
        image_url = _extract_image(entry, raw_content)
        detected_lang = "kn" if detect_language(f"{raw_title} {raw_content}") == "kn" else "en"

        articles.append(
            {
                "source_id": source.id,
                "original_url": url,
                "raw_title": raw_title,
                "raw_content": raw_content or None,
                "raw_language": detected_lang,
                "published_at": _parse_published(entry),
                "image_url": image_url,
                "author": entry.get("author"),
            }
        )
    return articles, None


def collect_all_articles(db: firestore.Client) -> tuple[list[dict], dict]:
    docs = list(db.collection("news_sources").stream())
    created_sources = seed_sources_if_empty(db, existing_docs=docs)

    sources = []
    for doc in docs:
        src = model_from_doc(NewsSource, doc)
        if src.feed_url in DEPRECATED_FEED_URLS and src.is_active:
            src.is_active = False
            src.last_failure_reason = "Deprecated/removed RSS feed (403/410)"
        sources.append(src)
    sources.extend(created_sources)

    results: list[dict] = []
    source_stats: dict = {}

    for source in sources:
        if not _should_fetch(source):
            source_stats[source.name] = {
                "fetched": 0,
                "failed": 0,
                "skipped": True,
                "health_status": source.health_status,
            }
            continue

        try:
            articles, error = _fetch_feed(source)
        except Exception as exc:
            error = f"Unexpected collector error: {exc}"
            articles = []

        now = datetime.now(timezone.utc)
        source.last_fetched = now
        if source.id:
            db.collection("news_sources").document(source.id).update({
                "last_fetched": now
            })

        if error:
            status_code = _extract_http_status(error)
            record_source_failure(db, source, error)
            if status_code in (404, 410):
                if source.consecutive_failures < MAX_CONSECUTIVE_FAILURES:
                    source.consecutive_failures = MAX_CONSECUTIVE_FAILURES
                    if source.id:
                        db.collection("news_sources").document(source.id).update(
                            {"consecutive_failures": MAX_CONSECUTIVE_FAILURES}
                        )
                disabled = auto_disable_if_needed(
                    db, source, max_failures=MAX_CONSECUTIVE_FAILURES
                )
            elif status_code in (401, 403):
                disabled = auto_disable_if_needed(db, source, max_failures=2)
            else:
                disabled = auto_disable_if_needed(
                    db, source, max_failures=MAX_CONSECUTIVE_FAILURES
                )
            source_stats[source.name] = {
                "fetched": 0,
                "failed": 1,
                "skipped": False,
                "health_status": source.health_status,
                "last_failure_reason": error,
                "auto_disabled": disabled,
            }
        else:
            record_source_success(db, source)
            results.extend(articles)
            source_stats[source.name] = {
                "fetched": len(articles),
                "failed": 0,
                "skipped": False,
                "health_status": source.health_status,
                "auto_disabled": False,
            }

    return results, source_stats
