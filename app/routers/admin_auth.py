import hashlib
import logging
import re
import secrets
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, status
from google.api_core.exceptions import GoogleAPICallError, RetryError
from google.cloud import firestore
from pydantic import BaseModel, Field, field_validator

from app.config import settings
from app.database import get_db, get_firestore_client
from app.security import (
    create_admin_session_token,
    get_current_admin,
    invalidate_session_cache,
    require_admin_api_key,
    require_admin_role,
)
from app.services.audit import log_admin_action


router = APIRouter(prefix="/admin/auth", tags=["Admin Auth"])
logger = logging.getLogger(__name__)
users_router = APIRouter(
    prefix="/admin/users",
    tags=["Admin Users"],
    dependencies=[Depends(require_admin_role)],
)
_ADMIN_CREDENTIAL_DOC = "primary"
_PBKDF2_ITERATIONS = 310_000
_VALID_LOGIN_ROLES = {"admin", "editor"}
_DUMMY_SALT = "00" * 16
_DUMMY_HASH = "00" * 32

_cred_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="admin-cred")

_LOGIN_WINDOW_SECONDS = 300.0
_LOGIN_MAX_PER_IP = 12
_LOGIN_MAX_PER_USER = 8
_LOGIN_MAX_TRACKED_KEYS = 5_000
_login_attempts_ip: dict[str, deque[float]] = {}
_login_attempts_user: dict[str, deque[float]] = {}
_login_lock = threading.Lock()


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        parts = [p.strip() for p in forwarded.split(",") if p.strip()]
        if parts:
            return parts[-1][:64]
    return request.client.host if request.client else "unknown"


def _prune_attempts(store: dict[str, deque[float]], cutoff: float) -> None:
    stale = [k for k, dq in store.items() if not dq or dq[-1] <= cutoff]
    for key in stale:
        store.pop(key, None)
    while len(store) > _LOGIN_MAX_TRACKED_KEYS:
        oldest = next(iter(store))
        store.pop(oldest, None)


def _check_login_rate_limit(ip: str, ident_lower: str) -> None:
    now = time.monotonic()
    cutoff = now - _LOGIN_WINDOW_SECONDS
    with _login_lock:
        for store, key, limit in (
            (_login_attempts_ip, ip, _LOGIN_MAX_PER_IP),
            (_login_attempts_user, ident_lower, _LOGIN_MAX_PER_USER),
        ):
            dq = store.get(key)
            if dq is not None:
                while dq and dq[0] <= cutoff:
                    dq.popleft()
                if len(dq) >= limit:
                    raise HTTPException(
                        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                        detail="Too many sign-in attempts. Please wait a few minutes and try again.",
                    )


def _record_login_failure(ip: str, ident_lower: str) -> None:
    now = time.monotonic()
    cutoff = now - _LOGIN_WINDOW_SECONDS
    with _login_lock:
        for store, key in (
            (_login_attempts_ip, ip),
            (_login_attempts_user, ident_lower),
        ):
            dq = store.setdefault(key, deque())
            while dq and dq[0] <= cutoff:
                dq.popleft()
            dq.append(now)
            if len(store) > _LOGIN_MAX_TRACKED_KEYS:
                _prune_attempts(store, cutoff)


def _clear_login_failures(ident_lower: str) -> None:
    with _login_lock:
        _login_attempts_user.pop(ident_lower, None)


def _hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), _PBKDF2_ITERATIONS
    ).hex()
    return salt, digest


def _password_matches(password: str, salt: str, expected: str) -> bool:
    try:
        _, actual = _hash_password(password, salt)
        return secrets.compare_digest(actual, expected)
    except (TypeError, ValueError):
        return False


def _validate_password(value: str) -> str:
    if len(value) < 8 or len(value) > 128:
        raise ValueError("Password must be between 8 and 128 characters.")
    if value.isspace():
        raise ValueError("Password cannot contain only spaces.")
    return value


class AdminLoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class AdminLoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_at: int
    username: str | None = None
    user_id: str | None = None
    is_primary: bool = True
    role: str = "admin"


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str

    @field_validator("new_password")
    @classmethod
    def validate_new_password(cls, value: str) -> str:
        return _validate_password(value)


class UserPayload(BaseModel):
    username: str = Field(min_length=3, max_length=50, pattern=r"^[A-Za-z0-9._-]+$")
    name: str = Field(min_length=2, max_length=100)
    email: str = Field(min_length=5, max_length=254)
    password: str | None = None
    is_active: bool = True
    role: str = Field(default="admin", pattern=r"^(admin|editor)$")

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        value = value.strip().lower()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
            raise ValueError("Enter a valid email address.")
        return value

    @field_validator("password")
    @classmethod
    def validate_optional_password(cls, value: str | None) -> str | None:
        return _validate_password(value) if value is not None else None


def _credential(db: firestore.Client) -> dict | None:
    """Return stored primary credential dict, None if no doc exists, or raise 503 on DB failure."""
    try:
        doc = (
            db.collection("admin_credentials")
            .document(_ADMIN_CREDENTIAL_DOC)
            .get(timeout=max(settings.firestore_health_timeout_seconds, 1.0))
        )
    except (GoogleAPICallError, RetryError, TimeoutError) as exc:
        logger.warning("Admin credential lookup failed (failing closed): %s", exc.__class__.__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service is temporarily unavailable. Please try again.",
        ) from exc
    return (doc.to_dict() or {}) if doc.exists else None


def _stored_credential_with_timeout() -> dict | None:
    timeout = max(settings.firestore_health_timeout_seconds, 1.0) + 0.5
    future = _cred_executor.submit(lambda: _credential(get_firestore_client()))
    try:
        return future.result(timeout=timeout)
    except HTTPException:
        raise
    except (GoogleAPICallError, RetryError, TimeoutError, FutureTimeout) as exc:
        logger.warning("Admin credential lookup timed out (failing closed): %s", exc.__class__.__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service is temporarily unavailable. Please try again.",
        ) from exc


def _primary_username(db: firestore.Client | None = None) -> str:
    cred = _credential(db) if db is not None else _stored_credential_with_timeout()
    if cred and cred.get("disabled") is True:
        return ""
    return str((cred or {}).get("username") or settings.admin_username)


def _is_primary_disabled(db: firestore.Client | None) -> bool:
    if db is None:
        return False
    cred = _credential(db)
    return bool(cred and cred.get("disabled") is True)


def _active_secondary_admin_count(db: firestore.Client, *, exclude_id: str | None = None) -> int:
    count = 0
    for doc in db.collection("app_users").stream():
        if exclude_id and doc.id == exclude_id:
            continue
        data = doc.to_dict() or {}
        if data.get("is_active", True) and str(data.get("role") or "admin").lower() == "admin":
            count += 1
    return count


def _authenticate_primary(username: str, password: str, db: firestore.Client | None = None) -> dict | None:
    credential = _credential(db) if db is not None else _stored_credential_with_timeout()
    if credential and credential.get("disabled") is True:
        return None
    if credential and credential.get("password_salt") and credential.get("password_hash"):
        valid_name = secrets.compare_digest(username, str(credential.get("username", "")))
        valid_password = _password_matches(
            password, str(credential.get("password_salt", "")), str(credential.get("password_hash", ""))
        )
        if valid_name and valid_password:
            return {
                "user_id": "primary",
                "username": str(credential.get("username") or username),
                "role": "admin",
                "is_primary": True,
                "token_version": int(credential.get("token_version", 0) or 0),
            }
        return None

    env_name_ok = secrets.compare_digest(username, settings.admin_username)
    env_password_ok = secrets.compare_digest(password, settings.admin_password)
    if env_name_ok and env_password_ok:
        return {
            "user_id": "primary",
            "username": username,
            "role": "admin",
            "is_primary": True,
            "token_version": 0,
        }
    return None


def _authenticate_secondary_admin(identifier: str, password: str, db: firestore.Client) -> dict | None:
    ident = identifier.strip()
    ident_lower = ident.lower()
    matches: list = []
    try:
        matches = list(
            db.collection("app_users")
            .where(filter=firestore.FieldFilter("username_lower", "==", ident_lower))
            .limit(2)
            .stream()
        )
        if not matches:
            matches = list(
                db.collection("app_users")
                .where(filter=firestore.FieldFilter("username", "==", ident))
                .limit(2)
                .stream()
            )
        if not matches and "@" in ident_lower:
            matches = list(
                db.collection("app_users")
                .where(filter=firestore.FieldFilter("email", "==", ident_lower))
                .limit(2)
                .stream()
            )
    except (GoogleAPICallError, RetryError, TimeoutError) as exc:
        logger.warning("Secondary admin lookup failed: %s", exc.__class__.__name__)
        return None

    checked_hash = False
    for doc in matches:
        data = doc.to_dict() or {}
        if not data.get("is_active", True):
            continue
        role = str(data.get("role") or "admin").lower()
        if role not in _VALID_LOGIN_ROLES:
            continue
        salt = str(data.get("password_salt") or "")
        expected = str(data.get("password_hash") or "")
        if salt and expected:
            checked_hash = True
            if _password_matches(password, salt, expected):
                return {
                    "user_id": doc.id,
                    "username": str(data.get("username") or ident),
                    "name": str(data.get("name") or ""),
                    "email": str(data.get("email") or ""),
                    "role": role,
                    "is_primary": False,
                    "token_version": int(data.get("token_version", 0) or 0),
                }

    # Constant-work mitigation against timing-based secondary username enumeration.
    if not checked_hash:
        _password_matches(password, _DUMMY_SALT, _DUMMY_HASH)
    return None


def _authenticate(username: str, password: str, db: firestore.Client | None = None) -> dict:
    primary = _authenticate_primary(username, password, db=db)
    if primary is not None:
        return primary

    if db is not None:
        secondary = _authenticate_secondary_admin(username, password, db)
        if secondary is not None:
            return secondary
    else:
        _password_matches(password, _DUMMY_SALT, _DUMMY_HASH)

    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")


@router.post("/login", response_model=AdminLoginResponse)
def login_admin(
    body: AdminLoginRequest,
    request: Request,
    db: firestore.Client = Depends(get_db),
) -> AdminLoginResponse:
    ident = body.username.strip()
    ident_lower = ident.lower()
    ip = _client_ip(request)
    _check_login_rate_limit(ip, ident_lower)

    try:
        account = _authenticate(ident, body.password, db=db)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_401_UNAUTHORIZED:
            _record_login_failure(ip, ident_lower)
            if db is not None:
                try:
                    log_admin_action(
                        db,
                        actor=ident[:64],
                        action="admin.login_failed",
                        target_type="admin_user",
                        target_title=ident[:64],
                        details={"ip": ip},
                    )
                except Exception:
                    pass
        raise

    _clear_login_failures(ident_lower)
    token, expires_at = create_admin_session_token(
        account["username"],
        user_id=account["user_id"],
        is_primary=account["is_primary"],
        role=account["role"],
        token_version=int(account.get("token_version", 0) or 0),
    )
    if db is not None:
        try:
            log_admin_action(
                db,
                actor=account["username"],
                action="admin.login_success",
                target_type="admin_user",
                target_id=account["user_id"],
                target_title=account["username"],
                details={"ip": ip, "role": account["role"]},
            )
        except Exception:
            pass
    return AdminLoginResponse(
        access_token=token,
        expires_at=expires_at,
        username=account["username"],
        user_id=account["user_id"],
        is_primary=account["is_primary"],
        role=account["role"],
    )


@router.get("/me")
def get_me(current_admin: dict = Depends(get_current_admin)) -> dict:
    return {
        "username": current_admin.get("username"),
        "user_id": current_admin.get("user_id"),
        "is_primary": bool(current_admin.get("is_primary", False)),
        "role": current_admin.get("role", "admin"),
        "auth_type": current_admin.get("auth_type", "session"),
    }


@router.post("/change-password", dependencies=[Depends(require_admin_api_key)])
def change_admin_password(
    body: PasswordChangeRequest,
    current_admin: dict = Depends(get_current_admin),
    db: firestore.Client = Depends(get_db),
) -> dict:
    if secrets.compare_digest(body.current_password, body.new_password):
        raise HTTPException(status_code=400, detail="New password must be different from the current password.")

    is_primary = bool(current_admin.get("is_primary", True))
    user_id = str(current_admin.get("user_id") or "")
    actor = str(current_admin.get("username") or settings.admin_username)

    if is_primary or user_id in ("", "primary", "api-key"):
        existing_cred = _credential(db) or {}
        if existing_cred.get("disabled") is True:
            raise HTTPException(status_code=404, detail="Primary admin account has been deleted.")
        username = str(existing_cred.get("username") or settings.admin_username)
        if _authenticate_primary(username, body.current_password, db=db) is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Current password is incorrect.")
        salt, password_hash = _hash_password(body.new_password)
        next_tv = int(existing_cred.get("token_version", 0) or 0) + 1
        db.collection("admin_credentials").document(_ADMIN_CREDENTIAL_DOC).set({
            "username": username,
            "password_salt": salt,
            "password_hash": password_hash,
            "token_version": next_tv,
            "updated_at": datetime.now(timezone.utc),
        })
        invalidate_session_cache("primary")
        log_admin_action(
            db,
            actor=actor,
            action="admin.password_change",
            target_type="admin_user",
            target_id="primary",
            target_title=username,
        )
        return {"message": "Admin password changed successfully. Please sign in again."}

    ref = db.collection("app_users").document(user_id)
    doc = ref.get()
    if not doc.exists:
        raise HTTPException(status_code=404, detail="Admin account not found.")
    data = doc.to_dict() or {}
    if not _password_matches(body.current_password, str(data.get("password_salt", "")), str(data.get("password_hash", ""))):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Current password is incorrect.")
    salt, password_hash = _hash_password(body.new_password)
    next_tv = int(data.get("token_version", 0) or 0) + 1
    ref.update({
        "password_salt": salt,
        "password_hash": password_hash,
        "token_version": next_tv,
        "updated_at": datetime.now(timezone.utc),
    })
    invalidate_session_cache(user_id)
    log_admin_action(
        db,
        actor=actor,
        action="admin.password_change",
        target_type="admin_user",
        target_id=user_id,
        target_title=str(data.get("username") or actor),
    )
    return {"message": "Your password has been changed successfully. Please sign in again."}


def _public_user(doc) -> dict:
    data = doc.to_dict() or {}
    return {
        "id": doc.id,
        "username": data.get("username", ""),
        "name": data.get("name", ""),
        "email": data.get("email", ""),
        "role": data.get("role", "admin"),
        "is_active": bool(data.get("is_active", True)),
        "is_primary": False,
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
    }


def _find_duplicate_username(db: firestore.Client, username: str, *, exclude_id: str | None = None) -> bool:
    username_lower = username.lower()
    seen_docs = list(
        db.collection("app_users")
        .where(filter=firestore.FieldFilter("username_lower", "==", username_lower))
        .limit(2)
        .stream()
    )
    for doc in seen_docs:
        if doc.id != exclude_id:
            return True
    # Also scan bounded legacy docs that predate username_lower.
    for doc in db.collection("app_users").limit(200).stream():
        if doc.id == exclude_id:
            continue
        existing_name = str((doc.to_dict() or {}).get("username") or "").lower()
        if existing_name == username_lower:
            return True
    return False


@users_router.get("")
def list_users(db: firestore.Client = Depends(get_db)) -> dict:
    users = [_public_user(doc) for doc in db.collection("app_users").stream()]
    users.sort(key=lambda item: item["username"].lower())
    cred = _credential(db)
    primary = None
    if not (cred and cred.get("disabled") is True):
        primary = {
            "id": "primary",
            "username": str((cred or {}).get("username") or settings.admin_username),
            "name": "Primary Admin",
            "email": "",
            "role": "admin",
            "is_active": True,
            "is_primary": True,
            "created_at": (cred or {}).get("created_at"),
            "updated_at": (cred or {}).get("updated_at"),
        }
    return {"total": len(users), "items": users, "primary": primary}


@users_router.post("", status_code=status.HTTP_201_CREATED)
def create_user(
    body: UserPayload,
    current_admin: dict = Depends(get_current_admin),
    db: firestore.Client = Depends(get_db),
) -> dict:
    if not body.password:
        raise HTTPException(status_code=422, detail="Password is required for a new admin account.")
    username = body.username.strip()
    primary_name = _primary_username(db)
    if primary_name and username.lower() == primary_name.lower():
        raise HTTPException(status_code=409, detail="That username is reserved for the primary admin account.")
    if _find_duplicate_username(db, username):
        raise HTTPException(status_code=409, detail="That username already exists.")
    dup_email = list(db.collection("app_users").where(filter=firestore.FieldFilter("email", "==", body.email)).limit(1).stream())
    if dup_email:
        raise HTTPException(status_code=409, detail="That email address is already in use.")
    salt, password_hash = _hash_password(body.password)
    now = datetime.now(timezone.utc)
    ref = db.collection("app_users").document()
    ref.set({
        "username": username,
        "username_lower": username.lower(),
        "name": body.name.strip(),
        "email": body.email,
        "role": body.role or "admin",
        "password_salt": salt,
        "password_hash": password_hash,
        "token_version": 0,
        "is_active": body.is_active,
        "created_at": now,
        "updated_at": now,
    })
    log_admin_action(
        db,
        actor=str(current_admin.get("username") or "admin"),
        action="admin_user.create",
        target_type="admin_user",
        target_id=ref.id,
        target_title=username,
        details={"role": body.role or "admin", "is_active": body.is_active},
    )
    return _public_user(ref.get())


@users_router.put("/{user_id}")
def update_user(
    user_id: str,
    body: UserPayload,
    current_admin: dict = Depends(get_current_admin),
    db: firestore.Client = Depends(get_db),
) -> dict:
    if user_id == "primary":
        raise HTTPException(
            status_code=400,
            detail="Use Security settings to change the primary admin password, or delete it once another admin exists.",
        )
    ref = db.collection("app_users").document(user_id)
    existing_doc = ref.get()
    if not existing_doc.exists:
        raise HTTPException(status_code=404, detail="Admin account not found.")
    existing = existing_doc.to_dict() or {}
    if str(current_admin.get("user_id") or "") == user_id and not body.is_active:
        raise HTTPException(status_code=400, detail="You cannot deactivate your own active admin account.")
    next_role = body.role or "admin"
    if (
        _is_primary_disabled(db)
        and existing.get("is_active", True)
        and str(existing.get("role") or "admin").lower() == "admin"
        and (not body.is_active or next_role != "admin")
        and _active_secondary_admin_count(db, exclude_id=user_id) == 0
    ):
        raise HTTPException(status_code=400, detail="Cannot remove or demote the last active admin account.")
    username = body.username.strip()
    primary_name = _primary_username(db)
    if primary_name and username.lower() == primary_name.lower():
        raise HTTPException(status_code=409, detail="That username is reserved for the primary admin account.")
    if _find_duplicate_username(db, username, exclude_id=user_id):
        raise HTTPException(status_code=409, detail="That username already exists.")
    dup_email = list(db.collection("app_users").where(filter=firestore.FieldFilter("email", "==", body.email)).limit(2).stream())
    if any(doc.id != user_id for doc in dup_email):
        raise HTTPException(status_code=409, detail="That email address is already in use.")

    should_revoke = bool(
        body.password
        or not body.is_active
        or next_role != str(existing.get("role") or "admin")
    )
    values = {
        "username": username,
        "username_lower": username.lower(),
        "name": body.name.strip(),
        "email": body.email,
        "role": next_role,
        "is_active": body.is_active,
        "updated_at": datetime.now(timezone.utc),
    }
    if body.password:
        values["password_salt"], values["password_hash"] = _hash_password(body.password)
    if should_revoke:
        values["token_version"] = int(existing.get("token_version", 0) or 0) + 1
    ref.update(values)
    invalidate_session_cache(user_id)
    log_admin_action(
        db,
        actor=str(current_admin.get("username") or "admin"),
        action="admin_user.update",
        target_type="admin_user",
        target_id=user_id,
        target_title=username,
        details={"role": next_role, "is_active": body.is_active, "password_reset": bool(body.password)},
    )
    return _public_user(ref.get())


@users_router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user(
    user_id: str,
    current_admin: dict = Depends(get_current_admin),
    db: firestore.Client = Depends(get_db),
) -> None:
    if str(current_admin.get("user_id") or "") == user_id:
        raise HTTPException(status_code=400, detail="You cannot delete your own signed-in admin account.")

    if user_id == "primary":
        existing_cred = _credential(db) or {}
        if existing_cred.get("disabled") is True:
            raise HTTPException(status_code=404, detail="Primary admin account has already been deleted.")
        if _active_secondary_admin_count(db) == 0:
            raise HTTPException(
                status_code=400,
                detail="Create at least one other active admin account before deleting the primary/demo admin.",
            )
        username = str(existing_cred.get("username") or settings.admin_username)
        next_tv = int(existing_cred.get("token_version", 0) or 0) + 1
        now = datetime.now(timezone.utc)
        db.collection("admin_credentials").document(_ADMIN_CREDENTIAL_DOC).set({
            "username": username,
            "disabled": True,
            "password_salt": "",
            "password_hash": "",
            "token_version": next_tv,
            "disabled_at": now,
            "disabled_by": str(current_admin.get("username") or "admin"),
            "updated_at": now,
        })
        invalidate_session_cache("primary")
        log_admin_action(
            db,
            actor=str(current_admin.get("username") or "admin"),
            action="admin_user.delete",
            target_type="admin_user",
            target_id="primary",
            target_title=username,
        )
        return None

    ref = db.collection("app_users").document(user_id)
    doc = ref.get()
    if not doc.exists:
        raise HTTPException(status_code=404, detail="Admin account not found.")
    data = doc.to_dict() or {}
    if (
        _is_primary_disabled(db)
        and data.get("is_active", True)
        and str(data.get("role") or "admin").lower() == "admin"
        and _active_secondary_admin_count(db, exclude_id=user_id) == 0
    ):
        raise HTTPException(status_code=400, detail="Cannot delete the last active admin account.")
    username = str(data.get("username") or user_id)
    ref.delete()
    invalidate_session_cache(user_id)
    log_admin_action(
        db,
        actor=str(current_admin.get("username") or "admin"),
        action="admin_user.delete",
        target_type="admin_user",
        target_id=user_id,
        target_title=username,
    )
    return None
