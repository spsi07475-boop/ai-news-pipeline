"""
app/services/collector.py
─────────────────────────────────────────────────────────────────────
News collector – fetches RSS/Atom feeds from NewsSource DB entries.
"""

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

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
        "name": "OneIndia Kannada",
        "domain": "kannada.oneindia.com",
        "feed_url": "https://kannada.oneindia.com/rss/feeds/kannada-news-fb.xml",
    },
    {
        "name": "Public TV",
        "domain": "publictv.in",
        "feed_url": "https://publictv.in/feed/",
    },
    {
        "name": "Udayavani",
        "domain": "udayavani.com",
        "feed_url": "https://www.udayavani.com/feed",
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
        "name": "NewsKarnataka",
        "domain": "newskarnataka.com",
        "feed_url": "https://newskarnataka.com/feed/",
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


def seed_sources_if_empty(db: firestore.Client) -> None:
    sources_ref = db.collection("news_sources")
    docs = list(sources_ref.stream())
    existing_feeds = {(doc.to_dict() or {}).get("feed_url") for doc in docs}
    missing_feeds = [source for source in DEFAULT_FEEDS if source["feed_url"] not in existing_feeds]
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


def _extract_image(entry: Any, content: str) -> str | None:
    if "media_content" in entry and len(entry["media_content"]) > 0:
        return entry["media_content"][0].get("url")
    if "media_thumbnail" in entry and len(entry["media_thumbnail"]) > 0:
        return entry["media_thumbnail"][0].get("url")
    if "enclosures" in entry:
        for enc in entry.enclosures:
            if enc.get("type", "").startswith("image/"):
                return enc.get("href")
    img_match = re.search(r'<img[^>]+src="([^">]+)"', content)
    if img_match:
        return img_match.group(1)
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
    try:
        resp = httpx.get(
            source.feed_url,
            timeout=15,
            follow_redirects=True,
            headers={"User-Agent": "NewsBot/2.0"},
        )
        resp.raise_for_status()
    except Exception as exc:
        reason = f"Error fetching {source.feed_url}: {exc}"
        return [], reason

    try:
        feed = feedparser.parse(resp.text)
    except Exception as exc:
        reason = f"Feed parse error for {source.feed_url}: {exc}"
        return [], reason

    if not feed.entries:
        return [], None

    articles: list[dict] = []
    for entry in feed.entries[: settings.max_articles_per_source]:
        url = entry.get("link", "").strip()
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
    seed_sources_if_empty(db)

    sources_ref = db.collection("news_sources").stream()
    sources = []
    for doc in sources_ref:
        sources.append(model_from_doc(NewsSource, doc))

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
            record_source_failure(db, source, error)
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
