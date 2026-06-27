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


def create_admin_session_token(username: str | None = None) -> tuple[str, int]:
    secret = _session_secret()
    if not secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Admin session signing is not configured on the server.",
        )

    expires_at = int(time.time()) + max(int(settings.admin_session_minutes), 1) * 60
    payload = {
        "sub": username or settings.admin_username,
        "role": "admin",
        "exp": expires_at,
    }
    payload_b64 = _b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signature = hmac.new(secret.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).digest()
    return f"{payload_b64}.{_b64encode(signature)}", expires_at


def verify_admin_session_token(token: str) -> bool:
    secret = _session_secret()
    if not token or not secret or "." not in token:
        return False

    payload_b64, signature_b64 = token.rsplit(".", 1)
    expected = hmac.new(secret.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).digest()

    try:
        provided = _b64decode(signature_b64)
        payload = json.loads(_b64decode(payload_b64))
    except Exception:
        return False

    if not hmac.compare_digest(provided, expected):
        return False
    if payload.get("role") != "admin":
        return False
    return int(payload.get("exp", 0)) > int(time.time())


def require_admin_api_key(
    x_api_key: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> None:
    """Require API key auth for admin routes."""
    # Production admin routes are always protected, even if an older Render
    # environment still contains ADMIN_AUTH_REQUIRED=false.
    if not settings.admin_auth_required and settings.app_env != "production":
        return

    bearer_token = None
    if authorization and authorization.lower().startswith("bearer "):
        bearer_token = authorization[7:].strip()

    if settings.api_key and (x_api_key == settings.api_key or bearer_token == settings.api_key):
        return

    if bearer_token and verify_admin_session_token(bearer_token):
        return

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing admin API key.",
    )

