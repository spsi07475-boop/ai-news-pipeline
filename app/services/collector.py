"""
app/services/collector.py
─────────────────────────────────────────────────────────────────────
News collector – fetches RSS/Atom feeds from NewsSource DB entries.

Key reliability guarantees
──────────────────────────
- A single source failure NEVER stops the pipeline.
- Every failure is recorded via monitoring.record_source_failure.
- Exponential backoff skips sources that have been failing recently.
- Sources are auto-disabled after MAX_CONSECUTIVE_FAILURES failures.
- Each retry attempt is logged at WARNING level with a reason.
"""

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import feedparser
import httpx
from sqlalchemy.orm import Session

from app.config import settings
from app.models import NewsSource
from app.services.monitoring import (
    BACKOFF_BASE_MINUTES,
    BACKOFF_MAX_EXPONENT,
    MAX_CONSECUTIVE_FAILURES,
    auto_disable_if_needed,
    record_source_failure,
    record_source_success,
)

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────
#  Seed Sources
# ─────────────────────────────────────────────────────────────────────

DEFAULT_FEEDS = [
    {
        "name": "Udayavani",
        "domain": "udayavani.com",
        "feed_url": "https://www.udayavani.com/feed",
    },
    {
        "name": "Daijiworld",
        "domain": "daijiworld.com",
        "feed_url": "https://www.daijiworld.com/rssfeed.xml",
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


def seed_sources_if_empty(db: Session) -> None:
    if db.query(NewsSource).count() == 0:
        logger.info("Database empty. Seeding default NewsSources...")
        for source_data in DEFAULT_FEEDS:
            source = NewsSource(**source_data)
            db.add(source)
        db.commit()


# ─────────────────────────────────────────────────────────────────────
#  Helpers
# ─────────────────────────────────────────────────────────────────────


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
    # 1. media_content
    if "media_content" in entry and len(entry["media_content"]) > 0:
        return entry["media_content"][0].get("url")

    # 2. media_thumbnail
    if "media_thumbnail" in entry and len(entry["media_thumbnail"]) > 0:
        return entry["media_thumbnail"][0].get("url")

    # 3. Enclosures
    if "enclosures" in entry:
        for enc in entry.enclosures:
            if enc.get("type", "").startswith("image/"):
                return enc.get("href")

    # 4. Extract from HTML content
    img_match = re.search(r'<img[^>]+src="([^">]+)"', content)
    if img_match:
        return img_match.group(1)

    return None


def _should_fetch(source: NewsSource) -> bool:
    """
    Decide whether it is time to fetch this source.

    - Inactive sources are always skipped.
    - Sources in exponential backoff are skipped until the window expires.
      Backoff is anchored to last_failure_at if available, otherwise last_fetched.
    """
    if not source.is_active:
        logger.debug(
            "[SKIP] %s is disabled (is_active=False)", source.name
        )
        return False

    if source.consecutive_failures > 0:
        # Use last_failure_at as the backoff anchor for accuracy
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
                logger.info(
                    "[BACKOFF] %s — %d consecutive failures, retry after %s "
                    "(backoff=%d min)",
                    source.name,
                    source.consecutive_failures,
                    retry_after.isoformat(),
                    backoff_minutes,
                )
                return False

    return True


# ─────────────────────────────────────────────────────────────────────
#  Feed fetcher — returns (articles, error_string | None)
# ─────────────────────────────────────────────────────────────────────


def _fetch_feed(source: NewsSource) -> tuple[list[dict], str | None]:
    """
    Download and parse a single RSS/Atom feed.

    Returns (articles, None) on success.
    Returns ([], error_reason) on failure — caller decides what to do.
    """
    logger.info(
        "[FETCH] %s — %s (consecutive_failures=%d)",
        source.name,
        source.feed_url,
        source.consecutive_failures,
    )
    try:
        resp = httpx.get(
            source.feed_url,
            timeout=15,
            follow_redirects=True,
            headers={"User-Agent": "NewsBot/2.0"},
        )
        resp.raise_for_status()
    except httpx.TimeoutException as exc:
        reason = f"Timeout fetching {source.feed_url}: {exc}"
        logger.warning("[RETRY] %s — %s", source.name, reason)
        return [], reason
    except httpx.HTTPStatusError as exc:
        reason = f"HTTP {exc.response.status_code} from {source.feed_url}"
        logger.warning("[RETRY] %s — %s", source.name, reason)
        return [], reason
    except Exception as exc:
        reason = f"Network error fetching {source.feed_url}: {exc}"
        logger.warning("[RETRY] %s — %s", source.name, reason)
        return [], reason

    try:
        feed = feedparser.parse(resp.text)
    except Exception as exc:
        reason = f"Feed parse error for {source.feed_url}: {exc}"
        logger.warning("[RETRY] %s — parse error: %s", source.name, reason)
        return [], reason

    if not feed.entries:
        # An empty but valid feed is not necessarily a failure — return success
        logger.info("[FETCH] %s — feed returned 0 entries", source.name)
        return [], None

    articles: list[dict] = []
    for entry in feed.entries[: settings.max_articles_per_source]:
        url = entry.get("link", "").strip()
        if not url:
            continue

        raw_content = _extract_content(entry).strip()
        image_url = _extract_image(entry, raw_content)

        articles.append(
            {
                "source_id": source.id,
                "original_url": url,
                "raw_title": (entry.get("title") or "Untitled").strip(),
                "raw_content": raw_content or None,
                "raw_language": "en",  # Default; translator will detect
                "published_at": _parse_published(entry),
                "image_url": image_url,
                "author": entry.get("author"),
            }
        )

    logger.info(
        "[FETCH OK] %s — collected %d articles", source.name, len(articles)
    )
    return articles, None


# ─────────────────────────────────────────────────────────────────────
#  Public interface
# ─────────────────────────────────────────────────────────────────────


def collect_all_articles(db: Session) -> tuple[list[dict], dict]:
    """
    Fetch all active feeds from the database.

    Failure isolation guarantee: an exception or empty response from any
    single source is recorded and the loop continues to the next source.
    One bad source NEVER halts the pipeline.

    Returns (articles, source_stats_dict).
    """
    seed_sources_if_empty(db)

    sources = db.query(NewsSource).all()
    results: list[dict] = []
    source_stats: dict = {}

    for source in sources:
        # ── Skip check (inactive / backoff window) ─────────────────
        if not _should_fetch(source):
            source_stats[source.name] = {
                "fetched": 0,
                "failed": 0,
                "approved": 0,
                "skipped": True,
                "health_status": source.health_status,
            }
            continue

        # ── Fetch — isolated per source ────────────────────────────
        try:
            articles, error = _fetch_feed(source)
        except Exception as exc:
            # Absolute safety net: _fetch_feed itself should never raise,
            # but if something truly unexpected happens we still continue.
            error = f"Unexpected collector error: {exc}"
            articles = []
            logger.error(
                "[SOURCE ERROR] %s — unexpected exception: %s",
                source.name,
                exc,
                exc_info=True,
            )

        # ── Update source timestamp ────────────────────────────────
        source.last_fetched = datetime.now(timezone.utc)

        if error:
            # Failure path
            record_source_failure(db, source, error)
            disabled = auto_disable_if_needed(
                db, source, max_failures=MAX_CONSECUTIVE_FAILURES
            )
            source_stats[source.name] = {
                "fetched": 0,
                "failed": 1,
                "approved": 0,
                "skipped": False,
                "health_status": source.health_status,
                "last_failure_reason": error,
                "auto_disabled": disabled,
            }
        else:
            # Success path (even if 0 articles — the feed itself responded)
            record_source_success(db, source)
            results.extend(articles)
            source_stats[source.name] = {
                "fetched": len(articles),
                "failed": 0,
                "approved": 0,
                "skipped": False,
                "health_status": source.health_status,
                "auto_disabled": False,
            }

    logger.info(
        "Collection complete — %d articles from %d sources (%d skipped)",
        len(results),
        sum(1 for s in source_stats.values() if not s.get("skipped")),
        sum(1 for s in source_stats.values() if s.get("skipped")),
    )
    return results, source_stats
