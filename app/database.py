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


def validate_firebase_credentials() -> None:
    """
    Validates that Firebase credentials exist and are properly formatted.
    Raises ValueError if configuration is invalid.
    """
    logger.info("Validating Firebase credentials...")
    
    project_id = settings.firebase_project_id
    client_email = settings.firebase_client_email
    private_key = settings.firebase_private_key
    
    logger.info(f"FIREBASE_PROJECT_ID configured: {bool(project_id)} (value: '{project_id}')")
    if client_email:
        parts = client_email.split("@")
        masked_email = f"{parts[0][:3]}...@{parts[1]}" if len(parts) > 1 else "invalid-email"
        logger.info(f"FIREBASE_CLIENT_EMAIL configured: True (value: '{masked_email}')")
    else:
        logger.info("FIREBASE_CLIENT_EMAIL configured: False")
        
    if private_key:
        clean_key = private_key.replace("\\n", "\n").strip("'\"").strip()
        has_begin = "BEGIN PRIVATE KEY" in clean_key
        has_end = "END PRIVATE KEY" in clean_key
        key_len = len(clean_key)
        
        payload = clean_key.replace("-----BEGIN PRIVATE KEY-----", "").replace("-----END PRIVATE KEY-----", "").strip()
        payload = payload.replace("\n", "").replace("\r", "")
        masked_payload = f"{payload[:15]}...{payload[-15:]}" if len(payload) > 30 else "too-short"
        
        logger.info(
            f"FIREBASE_PRIVATE_KEY configured: True (len={key_len}, BEGIN={has_begin}, END={has_end}, snippet='{masked_payload}')"
        )
    else:
        logger.info("FIREBASE_PRIVATE_KEY configured: False")

    if not project_id or not client_email or not private_key:
        missing = []
        if not project_id: missing.append("FIREBASE_PROJECT_ID")
        if not client_email: missing.append("FIREBASE_CLIENT_EMAIL")
        if not private_key: missing.append("FIREBASE_PRIVATE_KEY")
        raise ValueError(f"Missing required Firebase environment variables: {', '.join(missing)}")

    # Basic check for PEM format
    if "BEGIN PRIVATE KEY" not in private_key or "END PRIVATE KEY" not in private_key:
         raise ValueError("FIREBASE_PRIVATE_KEY is malformed: Missing BEGIN/END PRIVATE KEY headers.")


def init_db() -> None:
    """Initialize Firebase Admin SDK and Firestore client."""
    global _firestore_client
    
    if not firebase_admin._apps:
        try:
            validate_firebase_credentials()
            
            # 1. Handle possible escaped newline characters
            private_key = settings.firebase_private_key.replace("\\n", "\n")
            
            # 2. Strip any accidental surrounding quotes that might have been added in Render
            private_key = private_key.strip("'\"")
            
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
            _firestore_client = firestore.client(database_id="default")
            logger.info("Firestore client initialized with database_id='default'.")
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


def check_firestore_connectivity() -> None:
    """
    Checks if Firestore is accessible and the API is enabled.
    Raises specific errors for different failure modes to be caught during startup validation.
    """
    try:
        client = get_firestore_client()
        if not client:
            raise RuntimeError("Firestore client could not be initialized (check credentials configuration).")
        
        # Attempt to read a single document to verify API access and permissions
        list(client.collection("health_check").limit(1).stream())
    except Exception as exc:
        err_str = str(exc)
        if "has not been used in project" in err_str or "is disabled" in err_str or "does not exist for project" in err_str:
            raise RuntimeError(
                f"Cloud Firestore API is DISABLED for project '{settings.firebase_project_id}'.\n"
                "ACTION REQUIRED: Go to the Firebase Console -> Select your project -> Click 'Create Database' "
                "under 'Firestore Database' to enable the API."
            ) from exc
        elif "Permission denied" in err_str or "403" in err_str:
            raise RuntimeError(
                f"Permission denied accessing Firestore for project '{settings.firebase_project_id}'.\n"
                "ACTION REQUIRED: Verify your FIREBASE_CLIENT_EMAIL matches the project and has Firestore access."
            ) from exc
        elif "quota" in err_str.lower() or "limit exceeded" in err_str.lower() or "resource_exhausted" in err_str.lower():
            raise RuntimeError(
                f"Firestore API quota exceeded for project '{settings.firebase_project_id}'.\n"
                "ACTION REQUIRED: Enable billing in the Firebase Console or wait for the daily quota to reset."
            ) from exc
        elif "project" in err_str.lower() and ("not found" in err_str.lower() or "invalid" in err_str.lower()):
            raise RuntimeError(
                f"Invalid or missing Firebase project: '{settings.firebase_project_id}'.\n"
                "ACTION REQUIRED: Verify FIREBASE_PROJECT_ID exactly matches your Google Cloud project."
            ) from exc
        else:
            raise RuntimeError(f"Firestore connectivity/auth failed: {err_str}") from exc


def ping_db() -> bool:
    """Return True if the database is reachable (used by healthcheck endpoints without crashing)."""
    try:
        check_firestore_connectivity()
        return True
    except Exception as exc:
        logger.error("Firestore ping failed: %s", exc)
        return False
