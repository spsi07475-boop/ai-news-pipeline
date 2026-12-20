"""
app/services/audit.py
─────────────────────────────────────────────────────────────────────
Fail-safe admin audit logging to Firestore (`admin_audit_logs`).
"""

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from google.cloud import firestore

logger = logging.getLogger(__name__)


def log_admin_action(
    db: firestore.Client,
    *,
    actor: str,
    action: str,
    target_type: str,
    target_id: Optional[str] = None,
    target_title: Optional[str] = None,
    details: Optional[dict[str, Any]] = None,
) -> None:
    """Persist an admin audit record without interrupting the primary action."""
    try:
        log_id = str(uuid.uuid4())
        clean_title = (str(target_title).strip()[:200] if target_title else None)
        doc = {
            "id": log_id,
            "actor": str(actor or "unknown")[:100],
            "action": str(action)[:100],
            "target_type": str(target_type)[:64],
            "target_id": str(target_id)[:128] if target_id else None,
            "target_title": clean_title,
            "details": details if isinstance(details, dict) else {},
            "created_at": datetime.now(timezone.utc),
        }
        db.collection("admin_audit_logs").document(log_id).set(doc)
    except Exception as exc:
        logger.warning("Failed to write admin audit log (%s): %s", action, exc)
