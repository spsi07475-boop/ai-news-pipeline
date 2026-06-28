"""
app/routers/notification.py
─────────────────────────────────────────────────────────────────────
Router for handling public device registrations for push notifications.
"""

import hashlib
import logging
import re
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException, Request, status
from google.cloud import firestore
from pydantic import BaseModel, Field, field_validator

from app.database import get_db

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Notifications"])
_TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_:\-]+$")
_RATE_LIMIT_WINDOW_SECONDS = 60
_RATE_LIMIT_REQUESTS = 5
_registration_attempts: dict[str, deque[float]] = defaultdict(deque)
_registration_lock = threading.Lock()


class RegisterTokenRequest(BaseModel):
    token: str = Field(min_length=20, max_length=4096)

    @field_validator("token")
    @classmethod
    def validate_token(cls, value: str) -> str:
        value = value.strip()
        if not _TOKEN_PATTERN.fullmatch(value):
            raise ValueError("Invalid notification token format.")
        return value


def _enforce_registration_rate_limit(client_id: str) -> None:
    now = time.monotonic()
    cutoff = now - _RATE_LIMIT_WINDOW_SECONDS
    with _registration_lock:
        attempts = _registration_attempts[client_id]
        while attempts and attempts[0] <= cutoff:
            attempts.popleft()
        if len(attempts) >= _RATE_LIMIT_REQUESTS:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many notification registration attempts. Please try again shortly.",
            )
        attempts.append(now)


@router.post("/register", status_code=status.HTTP_200_OK)
def register_device(
    payload: RegisterTokenRequest,
    request: Request,
    db: firestore.Client = Depends(get_db),
):
    client_id = request.client.host if request.client else "unknown"
    _enforce_registration_rate_limit(client_id)
    token = payload.token

    try:
        token_id = hashlib.sha256(token.encode("utf-8")).hexdigest()
        doc_ref = db.collection("device_tokens").document(token_id)
        doc_ref.set({
            "token": token,
            "updated_at": datetime.now(timezone.utc),
        })
        logger.info("Registered a device notification token successfully.")
        return {"message": "Device token registered successfully."}
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to register a device notification token.")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to register notifications right now.",
        )
