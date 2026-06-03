"""
app/database.py
─────────────────────────────────────────────────────────────────────
Firebase Firestore setup and client access.
"""

import logging
import json
from typing import Generator
from app.config import settings

import firebase_admin
from firebase_admin import credentials, firestore

logger = logging.getLogger(__name__)

_firestore_client = None

def init_db() -> None:
    """Initialize Firebase Admin SDK and Firestore client."""
    global _firestore_client
    
    if not firebase_admin._apps:
        try:
            # Handle possible newline characters in private key
            private_key = settings.firebase_private_key.replace("\\n", "\n")
            
            cred_dict = {
                "type": "service_account",
                "project_id": settings.firebase_project_id,
                "private_key": private_key,
                "client_email": settings.firebase_client_email,
                "token_uri": "https://oauth2.googleapis.com/token",
            }
            
            cred = credentials.Certificate(cred_dict)
            firebase_admin.initialize_app(cred)
            logger.info("Firebase Admin SDK initialized.")
        except Exception as e:
            logger.error(f"Failed to initialize Firebase Admin SDK: {e}")
            # Do not crash immediately, maybe we are running in tests with mocks
            pass
            
    try:
        if firebase_admin._apps:
            _firestore_client = firestore.client()
            logger.info("Firestore client initialized.")
    except Exception as e:
        logger.error(f"Failed to initialize Firestore client: {e}")

def get_db() -> Generator[firestore.Client, None, None]:
    """FastAPI dependency that yields the Firestore client."""
    global _firestore_client
    if _firestore_client is None:
        init_db()
    yield _firestore_client

def get_firestore_client() -> firestore.Client:
    """Get the Firestore client directly for non-route usage."""
    global _firestore_client
    if _firestore_client is None:
        init_db()
    return _firestore_client

def ping_db() -> bool:
    """Return True if the database is reachable."""
    try:
        client = get_firestore_client()
        # Ping by trying to read a single document from a dummy collection
        list(client.collection("health_check").limit(1).stream())
        return True
    except Exception as exc:
        logger.error("Firestore ping failed: %s", exc)
        return False
