import logging
import base64
import hashlib
import hmac
import json
import secrets
import time
from fastapi import Header, HTTPException, status

from app.config import settings

logger = logging.getLogger(__name__)
_EPHEMERAL_SESSION_SECRET = secrets.token_urlsafe(48)


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def _session_secret() -> str:
    # Local/demo installs still receive cryptographically signed sessions. A
    # production deployment must set ADMIN_SESSION_SECRET (validated at startup).
    return settings.admin_session_secret or settings.api_key or _EPHEMERAL_SESSION_SECRET


def validate_admin_credentials(username: str, password: str) -> None:
    if not settings.admin_password:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Admin login is not configured on the server.",
        )

    valid_username = secrets.compare_digest(username, settings.admin_username)
    valid_password = secrets.compare_digest(password, settings.admin_password)
    if not (valid_username and valid_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid admin username or password.",
        )


def create_admin_session_token(
    username: str | None = None,
    *,
    user_id: str | None = None,
    is_primary: bool = True,
    role: str = "admin",
) -> tuple[str, int]:
    secret = _session_secret()
    if not secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Admin session signing is not configured on the server.",
        )

    expires_at = int(time.time()) + max(int(settings.admin_session_minutes), 1) * 60
    payload = {
        "sub": username or settings.admin_username,
        "role": role,
        "user_id": user_id or ("primary" if is_primary else None),
        "is_primary": bool(is_primary),
        "exp": expires_at,
    }
    payload_b64 = _b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signature = hmac.new(secret.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).digest()
    return f"{payload_b64}.{_b64encode(signature)}", expires_at


def decode_admin_session_token(token: str) -> dict | None:
    secret = _session_secret()
    if not token or not secret or "." not in token:
        return None

    payload_b64, signature_b64 = token.rsplit(".", 1)
    expected = hmac.new(secret.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).digest()

    try:
        provided = _b64decode(signature_b64)
        payload = json.loads(_b64decode(payload_b64))
    except Exception:
        return None

    if not hmac.compare_digest(provided, expected):
        return None
    if payload.get("role") != "admin":
        return None
    if int(payload.get("exp", 0)) <= int(time.time()):
        return None
    return payload


def verify_admin_session_token(token: str) -> bool:
    return decode_admin_session_token(token) is not None


def get_current_admin(
    x_api_key: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> dict:
    """Resolve the currently authenticated admin identity (session token, API key, or local dev)."""
    if not settings.admin_auth_required and settings.app_env != "production":
        return {
            "username": settings.admin_username or "dev-admin",
            "role": "admin",
            "user_id": "primary",
            "is_primary": True,
            "auth_type": "dev",
        }

    bearer_token = None
    if authorization and authorization.lower().startswith("bearer "):
        bearer_token = authorization[7:].strip()

    if settings.api_key and (x_api_key == settings.api_key or bearer_token == settings.api_key):
        return {
            "username": "api-key",
            "role": "admin",
            "user_id": "api-key",
            "is_primary": True,
            "auth_type": "api_key",
        }

    if bearer_token:
        payload = decode_admin_session_token(bearer_token)
        if payload:
            is_primary = bool(payload.get("is_primary", payload.get("user_id") in (None, "primary")))
            return {
                "username": str(payload.get("sub") or settings.admin_username),
                "role": str(payload.get("role") or "admin"),
                "user_id": str(payload.get("user_id") or ("primary" if is_primary else "")),
                "is_primary": is_primary,
                "auth_type": "session",
            }

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing admin API key.",
    )


def require_admin_api_key(
    x_api_key: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> None:
    """Require API key or valid admin session auth for admin routes."""
    get_current_admin(x_api_key=x_api_key, authorization=authorization)

