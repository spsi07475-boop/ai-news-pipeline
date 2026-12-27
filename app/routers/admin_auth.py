import hashlib
import logging
import re
import secrets
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from google.cloud import firestore
from google.api_core.exceptions import GoogleAPICallError, RetryError
from pydantic import BaseModel, Field, field_validator

from app.config import settings
from app.database import get_db, get_firestore_client
from app.security import create_admin_session_token, get_current_admin, require_admin_api_key
from app.services.audit import log_admin_action


router = APIRouter(prefix="/admin/auth", tags=["Admin Auth"])
logger = logging.getLogger(__name__)
users_router = APIRouter(
    prefix="/admin/users",
    tags=["Admin Users"],
    dependencies=[Depends(require_admin_api_key)],
)
_ADMIN_CREDENTIAL_DOC = "primary"
_PBKDF2_ITERATIONS = 310_000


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
    try:
        doc = (
            db.collection("admin_credentials")
            .document(_ADMIN_CREDENTIAL_DOC)
            .get(timeout=max(settings.firestore_health_timeout_seconds, 1.0))
        )
    except (GoogleAPICallError, RetryError, TimeoutError) as exc:
        logger.warning("Admin credential lookup failed; using configured credentials: %s", exc.__class__.__name__)
        return None
    return (doc.to_dict() or {}) if doc.exists else None


def _stored_credential_with_timeout() -> dict | None:
    timeout = max(settings.firestore_health_timeout_seconds, 1.0) + 0.5
    executor = ThreadPoolExecutor(max_workers=1)
    future = executor.submit(lambda: _credential(get_firestore_client()))
    try:
        return future.result(timeout=timeout)
    except (GoogleAPICallError, RetryError, TimeoutError, FutureTimeout) as exc:
        logger.warning("Admin credential lookup timed out or failed: %s", exc.__class__.__name__)
        return None
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


def _primary_username(db: firestore.Client | None = None) -> str:
    cred = _credential(db) if db is not None else _stored_credential_with_timeout()
    return str((cred or {}).get("username") or settings.admin_username)


def _authenticate_primary(username: str, password: str, db: firestore.Client | None = None) -> bool:
    credential = _credential(db) if db is not None else _stored_credential_with_timeout()
    if credential and credential.get("password_salt") and credential.get("password_hash"):
        valid_name = secrets.compare_digest(username, str(credential.get("username", "")))
        valid_password = _password_matches(
            password, str(credential.get("password_salt", "")), str(credential.get("password_hash", ""))
        )
        return valid_name and valid_password

    env_name_ok = secrets.compare_digest(username, settings.admin_username)
    env_password_ok = secrets.compare_digest(password, settings.admin_password)
    return env_name_ok and env_password_ok


def _authenticate_secondary_admin(identifier: str, password: str, db: firestore.Client) -> dict | None:
    ident = identifier.strip()
    ident_lower = ident.lower()
    matches: list = []
    try:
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

    for doc in matches:
        data = doc.to_dict() or {}
        if not data.get("is_active", True):
            continue
        role = str(data.get("role") or "admin").lower()
        if role != "admin":
            continue
        salt = str(data.get("password_salt") or "")
        expected = str(data.get("password_hash") or "")
        if salt and expected and _password_matches(password, salt, expected):
            return {
                "user_id": doc.id,
                "username": str(data.get("username") or ident),
                "name": str(data.get("name") or ""),
                "email": str(data.get("email") or ""),
                "role": "admin",
                "is_primary": False,
            }
    return None


def _authenticate(username: str, password: str, db: firestore.Client | None = None) -> dict:
    if _authenticate_primary(username, password, db=db):
        return {
            "user_id": "primary",
            "username": username,
            "role": "admin",
            "is_primary": True,
        }

    if db is not None:
        secondary = _authenticate_secondary_admin(username, password, db)
        if secondary is not None:
            return secondary

    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")


@router.post("/login", response_model=AdminLoginResponse)
def login_admin(body: AdminLoginRequest, db: firestore.Client = Depends(get_db)) -> AdminLoginResponse:
    ident = body.username.strip()
    account = _authenticate(ident, body.password, db=db)
    token, expires_at = create_admin_session_token(
        account["username"],
        user_id=account["user_id"],
        is_primary=account["is_primary"],
        role=account["role"],
    )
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
        username = _primary_username(db)
        if not _authenticate_primary(username, body.current_password, db=db):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Current password is incorrect.")
        salt, password_hash = _hash_password(body.new_password)
        db.collection("admin_credentials").document(_ADMIN_CREDENTIAL_DOC).set({
            "username": username,
            "password_salt": salt,
            "password_hash": password_hash,
            "updated_at": datetime.now(timezone.utc),
        })
        log_admin_action(
            db,
            actor=actor,
            action="admin.password_change",
            target_type="admin_user",
            target_id="primary",
            target_title=username,
        )
        return {"message": "Admin password changed successfully."}

    ref = db.collection("app_users").document(user_id)
    doc = ref.get()
    if not doc.exists:
        raise HTTPException(status_code=404, detail="Admin account not found.")
    data = doc.to_dict() or {}
    if not _password_matches(body.current_password, str(data.get("password_salt", "")), str(data.get("password_hash", ""))):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Current password is incorrect.")
    salt, password_hash = _hash_password(body.new_password)
    ref.update({
        "password_salt": salt,
        "password_hash": password_hash,
        "updated_at": datetime.now(timezone.utc),
    })
    log_admin_action(
        db,
        actor=actor,
        action="admin.password_change",
        target_type="admin_user",
        target_id=user_id,
        target_title=str(data.get("username") or actor),
    )
    return {"message": "Your password has been changed successfully."}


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


@users_router.get("")
def list_users(db: firestore.Client = Depends(get_db)) -> dict:
    users = [_public_user(doc) for doc in db.collection("app_users").stream()]
    users.sort(key=lambda item: item["username"].lower())
    return {"total": len(users), "items": users}


@users_router.post("", status_code=status.HTTP_201_CREATED)
def create_user(
    body: UserPayload,
    current_admin: dict = Depends(get_current_admin),
    db: firestore.Client = Depends(get_db),
) -> dict:
    if not body.password:
        raise HTTPException(status_code=422, detail="Password is required for a new admin account.")
    username = body.username.strip()
    if username.lower() == _primary_username(db).lower():
        raise HTTPException(status_code=409, detail="That username is reserved for the primary admin account.")
    duplicate = list(db.collection("app_users").where(filter=firestore.FieldFilter("username", "==", username)).limit(1).stream())
    if duplicate:
        raise HTTPException(status_code=409, detail="That username already exists.")
    dup_email = list(db.collection("app_users").where(filter=firestore.FieldFilter("email", "==", body.email)).limit(1).stream())
    if dup_email:
        raise HTTPException(status_code=409, detail="That email address is already in use.")
    salt, password_hash = _hash_password(body.password)
    now = datetime.now(timezone.utc)
    ref = db.collection("app_users").document()
    ref.set({
        "username": username,
        "name": body.name.strip(),
        "email": body.email,
        "role": body.role or "admin",
        "password_salt": salt,
        "password_hash": password_hash,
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
    ref = db.collection("app_users").document(user_id)
    if not ref.get().exists:
        raise HTTPException(status_code=404, detail="Admin account not found.")
    if str(current_admin.get("user_id") or "") == user_id and not body.is_active:
        raise HTTPException(status_code=400, detail="You cannot deactivate your own active admin account.")
    username = body.username.strip()
    if username.lower() == _primary_username(db).lower():
        raise HTTPException(status_code=409, detail="That username is reserved for the primary admin account.")
    duplicate = list(db.collection("app_users").where(filter=firestore.FieldFilter("username", "==", username)).limit(2).stream())
    if any(doc.id != user_id for doc in duplicate):
        raise HTTPException(status_code=409, detail="That username already exists.")
    dup_email = list(db.collection("app_users").where(filter=firestore.FieldFilter("email", "==", body.email)).limit(2).stream())
    if any(doc.id != user_id for doc in dup_email):
        raise HTTPException(status_code=409, detail="That email address is already in use.")
    values = {
        "username": username,
        "name": body.name.strip(),
        "email": body.email,
        "role": body.role or "admin",
        "is_active": body.is_active,
        "updated_at": datetime.now(timezone.utc),
    }
    if body.password:
        values["password_salt"], values["password_hash"] = _hash_password(body.password)
    ref.update(values)
    log_admin_action(
        db,
        actor=str(current_admin.get("username") or "admin"),
        action="admin_user.update",
        target_type="admin_user",
        target_id=user_id,
        target_title=username,
        details={"role": body.role or "admin", "is_active": body.is_active, "password_reset": bool(body.password)},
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
    ref = db.collection("app_users").document(user_id)
    doc = ref.get()
    if not doc.exists:
        raise HTTPException(status_code=404, detail="Admin account not found.")
    username = str((doc.to_dict() or {}).get("username") or user_id)
    ref.delete()
    log_admin_action(
        db,
        actor=str(current_admin.get("username") or "admin"),
        action="admin_user.delete",
        target_type="admin_user",
        target_id=user_id,
        target_title=username,
    )
    return None
