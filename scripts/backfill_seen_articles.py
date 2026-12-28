"""
scripts/backfill_seen_articles.py
─────────────────────────────────────────────────────────────────────
One-time idempotent backfill script that populates `seen_articles` and
`content_fingerprints` from existing `news_articles` using cursor pagination
(`order_by("__name__")` + `start_after(last_doc)`), then records
`system_state/seen_articles_backfill` with `completed: True`.

Usage:
    python scripts/backfill_seen_articles.py
"""

from __future__ import annotations

import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Ensure project root is importable when invoked as `python scripts/backfill_seen_articles.py`
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.database import get_firestore_client, init_db
from app.models import ArticleStatus
from app.services.dedup import clear_seen_keys_cache, content_fingerprint

logger = logging.getLogger(__name__)

_ACTIVE_STATUSES = {
    ArticleStatus.DRAFT.value,
    ArticleStatus.PENDING_REVIEW.value,
    ArticleStatus.PUBLISHED.value,
}
_MAX_BATCH_OPS = 400


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _fetch_article_page(db: Any, batch_size: int, last_doc: Any | None) -> list[Any]:
    query = db.collection("news_articles").order_by("__name__")
    if hasattr(query, "select"):
        try:
            query = query.select(
                ["dedup_key", "url_hash", "content_fingerprint", "status", "created_at"]
            )
        except Exception:
            pass
    if last_doc is not None:
        query = query.start_after(last_doc)
    query = query.limit(batch_size)
    return list(query.stream())


def backfill_seen_articles(db: Any, batch_size: int = 500) -> dict[str, int]:
    """
    Cursor-paginate `news_articles` and backfill `seen_articles` and
    `content_fingerprints`, then mark `system_state/seen_articles_backfill`.
    """
    now = _utcnow()
    empty_fp = content_fingerprint("")

    seen_ref = db.collection("seen_articles")
    fp_ref = db.collection("content_fingerprints")

    articles_scanned = 0
    seen_written = 0
    fingerprints_written = 0
    active_fps_seen: set[str] = set()
    last_doc = None

    while True:
        docs = _fetch_article_page(db, batch_size, last_doc)
        if not docs:
            break

        has_batch = hasattr(db, "batch")
        batch = db.batch() if has_batch else None
        ops_in_batch = 0

        def _write_doc(ref: Any, payload: dict[str, Any]) -> None:
            nonlocal batch, ops_in_batch
            if batch is not None:
                batch.set(ref, payload)
                ops_in_batch += 1
                if ops_in_batch >= _MAX_BATCH_OPS:
                    batch.commit()
                    batch = db.batch()
                    ops_in_batch = 0
            else:
                ref.set(payload)

        for doc in docs:
            articles_scanned += 1
            data = doc.to_dict() or {}
            created_at = data.get("created_at") or now
            d_key = (data.get("dedup_key") or "").strip()
            u_hash = (data.get("url_hash") or "").strip()

            primary_key = d_key or u_hash
            if primary_key:
                _write_doc(
                    seen_ref.document(primary_key),
                    {
                        "dedup_key": d_key or primary_key,
                        "url_hash": u_hash or primary_key,
                        "article_id": doc.id,
                        "created_at": created_at,
                    },
                )
                seen_written += 1

            if u_hash and u_hash != primary_key:
                _write_doc(
                    seen_ref.document(u_hash),
                    {
                        "dedup_key": d_key or u_hash,
                        "url_hash": u_hash,
                        "article_id": doc.id,
                        "created_at": created_at,
                    },
                )
                seen_written += 1

            fp = (data.get("content_fingerprint") or "").strip()
            status = data.get("status") or ""
            if fp and fp != empty_fp:
                is_active = status in _ACTIVE_STATUSES
                if is_active or fp not in active_fps_seen:
                    if is_active:
                        active_fps_seen.add(fp)
                    _write_doc(
                        fp_ref.document(fp),
                        {
                            "fingerprint": fp,
                            "article_id": doc.id,
                            "status": status,
                            "created_at": created_at,
                        },
                    )
                    fingerprints_written += 1

        if batch is not None and ops_in_batch > 0:
            batch.commit()

        last_doc = docs[-1]
        if len(docs) < batch_size:
            break

    db.collection("system_state").document("seen_articles_backfill").set(
        {
            "completed": True,
            "updated_at": _utcnow(),
            "count": articles_scanned,
            "seen_articles_written": seen_written,
            "fingerprints_written": fingerprints_written,
        }
    )
    clear_seen_keys_cache()

    return {
        "articles_scanned": articles_scanned,
        "seen_articles_written": seen_written,
        "fingerprints_written": fingerprints_written,
    }


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    init_db()
    db = get_firestore_client()
    result = backfill_seen_articles(db)
    logger.info("Backfill complete: %s", result)


if __name__ == "__main__":
    main()
