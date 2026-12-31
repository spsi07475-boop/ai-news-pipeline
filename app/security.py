import base64
import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
from fastapi import Depends, Header, HTTPException, status
from google.api_core.exceptions import GoogleAPICallError, RetryError
from google.cloud import firestore

from app.config import settings
from app.database import get_db

logger = logging.getLogger(__name__)
_EPHEMERAL_SESSION_SECRET = secrets.token_urlsafe(48)
_VALID_ROLES = {"admin", "editor"}
_REVOCATION_CACHE_TTL_SECONDS = 30.0
_revocation_cache: dict[str, tuple[float, bool, int, str]] = {}
_revocation_lock = threading.Lock()


def invalidate_session_cache(user_id: str | None = None) -> None:
    with _revocation_lock:
        if user_id is None:
            _revocation_cache.clear()
        else:
            _revocation_cache.pop(user_id, None)


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def _session_secret() -> str:
    # Prefer dedicated ADMIN_SESSION_SECRET. When unset, derive a domain-separated
    # signing key from API_KEY rather than reusing the raw API key directly.
    if settings.admin_session_secret:
        return settings.admin_session_secret
    if settings.api_key:
        return hmac.new(
            settings.api_key.encode("utf-8"),
            b"samaya-admin-session-v1",
            hashlib.sha256,
        ).hexdigest()
    return _EPHEMERAL_SESSION_SECRET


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
    token_version: int = 0,
) -> tuple[str, int]:
    secret = _session_secret()
    if not secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Admin session signing is not configured on the server.",
        )

    resolved_role = role if role in _VALID_ROLES else "editor"
    expires_at = int(time.time()) + max(int(settings.admin_session_minutes), 1) * 60
    payload = {
        "sub": username or settings.admin_username,
        "role": resolved_role,
        "user_id": user_id or ("primary" if is_primary else None),
        "is_primary": bool(is_primary),
        "tv": int(token_version or 0),
        "jti": secrets.token_hex(12),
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
        exp = int(payload.get("exp", 0))
    except Exception:
        return None

    if not hmac.compare_digest(provided, expected):
        return None
    if payload.get("role") not in _VALID_ROLES:
        return None
    if exp <= int(time.time()):
        return None
    return payload


def verify_admin_session_token(token: str) -> bool:
    return decode_admin_session_token(token) is not None


def _lookup_session_state(
    db: firestore.Client | None,
    *,
    is_primary: bool,
    user_id: str,
    fallback_role: str,
) -> tuple[bool, int, str] | None:
    """Return (is_active, token_version, role), or None if unavailable."""
    if db is None:
        return None

    cache_key = "primary" if is_primary else user_id
    now = time.monotonic()
    with _revocation_lock:
        cached = _revocation_cache.get(cache_key)
        if cached and now - cached[0] < _REVOCATION_CACHE_TTL_SECONDS:
            return cached[1], cached[2], cached[3]

    try:
        if is_primary:
            doc = (
                db.collection("admin_credentials")
                .document("primary")
                .get(timeout=max(settings.firestore_health_timeout_seconds, 1.0))
            )
            if not doc.exists:
                state = (True, 0, "admin")
            else:
                data = doc.to_dict() or {}
                if data.get("disabled") is True:
                    state = (False, -1, "admin")
                else:
                    state = (True, int(data.get("token_version", 0) or 0), "admin")
        else:
            doc = (
                db.collection("app_users")
                .document(user_id)
                .get(timeout=max(settings.firestore_health_timeout_seconds, 1.0))
            )
            if not doc.exists:
                state = (False, -1, fallback_role)
            else:
                data = doc.to_dict() or {}
                role = str(data.get("role") or "admin").lower()
                if role not in _VALID_ROLES:
                    role = "editor"
                state = (
                    bool(data.get("is_active", True)),
                    int(data.get("token_version", 0) or 0),
                    role,
                )
    except (GoogleAPICallError, RetryError, TimeoutError) as exc:
        logger.warning("Session revocation lookup failed for %s: %s", cache_key, exc.__class__.__name__)
        return None

    with _revocation_lock:
        if len(_revocation_cache) > 500:
            _revocation_cache.clear()
        _revocation_cache[cache_key] = (now, state[0], state[1], state[2])
    return state


def get_current_admin(
    x_api_key: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
    db: firestore.Client | None = Depends(get_db),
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

    if settings.api_key:
        x_key_ok = bool(x_api_key) and secrets.compare_digest(x_api_key, settings.api_key)
        bearer_key_ok = bool(bearer_token) and secrets.compare_digest(bearer_token, settings.api_key)
        if x_key_ok or bearer_key_ok:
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
            user_id = str(payload.get("user_id") or ("primary" if is_primary else ""))
            role = str(payload.get("role") or "admin")
            try:
                token_version = int(payload.get("tv", 0) or 0)
            except (TypeError, ValueError):
                token_version = -1

            state = _lookup_session_state(
                db,
                is_primary=is_primary,
                user_id=user_id,
                fallback_role=role,
            )
            if state is not None:
                is_active, current_tv, current_role = state
                if not is_active or token_version != current_tv:
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail="Session has been revoked. Please sign in again.",
                    )
                role = current_role

            return {
                "username": str(payload.get("sub") or settings.admin_username),
                "role": role,
                "user_id": user_id,
                "is_primary": is_primary,
                "auth_type": "session",
            }

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing admin API key.",
    )


def require_admin_api_key(
    current_admin: dict = Depends(get_current_admin),
) -> None:
    """Require API key or valid admin/editor session auth for admin routes."""
    _ = current_admin


def require_admin_role(
    current_admin: dict = Depends(get_current_admin),
) -> dict:
    """Require full admin role (blocks editor accounts from ops/broadcast/source actions)."""
    if current_admin.get("role") != "admin" and not current_admin.get("is_primary"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges are required for this action.",
        )
    return current_admin


def require_primary_admin(
    current_admin: dict = Depends(get_current_admin),
) -> dict:
    """Require primary admin (or server API key) for user management, backups, and audit logs."""
    if not current_admin.get("is_primary"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Primary admin privileges are required for this action.",
        )
    return current_admin
