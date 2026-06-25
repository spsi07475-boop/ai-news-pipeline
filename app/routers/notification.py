"""
app/routers/notification.py
─────────────────────────────────────────────────────────────────────
Router for handling public device registrations for push notifications.
"""

import logging
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException, status
from google.cloud import firestore
from pydantic import BaseModel

from app.database import get_db

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Notifications"])


class RegisterTokenRequest(BaseModel):
    token: str


@router.post("/register", status_code=status.HTTP_200_OK)
def register_device(
    payload: RegisterTokenRequest,
    db: firestore.Client = Depends(get_db),
):
    token = payload.token.strip()
    if not token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Token cannot be empty.",
        )

    try:
        doc_ref = db.collection("device_tokens").document(token)
        doc_ref.set({
            "token": token,
            "created_at": datetime.now(timezone.utc)
        })
        logger.info(f"Registered device token successfully: {token[:15]}...")
        return {"message": "Device token registered successfully."}
    except Exception as e:
        logger.error(f"Failed to register device token: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to register device token: {str(e)}"
        )
