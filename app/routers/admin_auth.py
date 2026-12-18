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
from app.security import create_admin_session_token, require_admin_api_key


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


def _authenticate(username: str, password: str, db: firestore.Client | None = None) -> None:
    credential = _credential(db) if db is not None else _stored_credential_with_timeout()
    if credential and credential.get("password_salt") and credential.get("password_hash"):
        valid_name = secrets.compare_digest(username, str(credential.get("username", "")))
        valid_password = _password_matches(
            password, str(credential.get("password_salt", "")), str(credential.get("password_hash", ""))
        )
        if valid_name and valid_password:
            return
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")

    env_name_ok = secrets.compare_digest(username, settings.admin_username)
    env_password_ok = secrets.compare_digest(password, settings.admin_password)
    if env_name_ok and env_password_ok:
        return

    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")


@router.post("/login", response_model=AdminLoginResponse)
def login_admin(body: AdminLoginRequest, db: firestore.Client = Depends(get_db)) -> AdminLoginResponse:
    _authenticate(body.username.strip(), body.password, db=db)
    token, expires_at = create_admin_session_token(body.username.strip())
    return AdminLoginResponse(access_token=token, expires_at=expires_at)


@router.post("/change-password", dependencies=[Depends(require_admin_api_key)])
def change_admin_password(body: PasswordChangeRequest, db: firestore.Client = Depends(get_db)) -> dict:
    username = (_credential(db) or {}).get("username", settings.admin_username)
    _authenticate(username, body.current_password, db=db)
    if secrets.compare_digest(body.current_password, body.new_password):
        raise HTTPException(status_code=400, detail="New password must be different from the current password.")
    salt, password_hash = _hash_password(body.new_password)
    db.collection("admin_credentials").document(_ADMIN_CREDENTIAL_DOC).set({
        "username": username,
        "password_salt": salt,
        "password_hash": password_hash,
        "updated_at": datetime.now(timezone.utc),
    })
    return {"message": "Admin password changed successfully."}


def _public_user(doc) -> dict:
    data = doc.to_dict() or {}
    return {
        "id": doc.id,
        "username": data.get("username", ""),
        "name": data.get("name", ""),
        "email": data.get("email", ""),
        "is_active": bool(data.get("is_active", True)),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
    }


@users_router.get("")
def list_users(db: firestore.Client = Depends(get_db)) -> dict:
    users = [_public_user(doc) for doc in db.collection("app_users").stream()]
    users.sort(key=lambda item: item["username"].lower())
    return {"total": len(users), "items": users}


@users_router.post("", status_code=status.HTTP_201_CREATED)
def create_user(body: UserPayload, db: firestore.Client = Depends(get_db)) -> dict:
    if not body.password:
        raise HTTPException(status_code=422, detail="Password is required for a new user.")
    duplicate = list(db.collection("app_users").where(filter=firestore.FieldFilter("username", "==", body.username)).limit(1).stream())
    if duplicate:
        raise HTTPException(status_code=409, detail="That username already exists.")
    salt, password_hash = _hash_password(body.password)
    now = datetime.now(timezone.utc)
    ref = db.collection("app_users").document()
    ref.set({
        "username": body.username.strip(), "name": body.name.strip(), "email": body.email,
        "password_salt": salt, "password_hash": password_hash, "is_active": body.is_active,
        "created_at": now, "updated_at": now,
    })
    return _public_user(ref.get())


@users_router.put("/{user_id}")
def update_user(user_id: str, body: UserPayload, db: firestore.Client = Depends(get_db)) -> dict:
    ref = db.collection("app_users").document(user_id)
    if not ref.get().exists:
        raise HTTPException(status_code=404, detail="User not found.")
    duplicate = list(db.collection("app_users").where(filter=firestore.FieldFilter("username", "==", body.username)).stream())
    if any(doc.id != user_id for doc in duplicate):
        raise HTTPException(status_code=409, detail="That username already exists.")
    values = {"username": body.username.strip(), "name": body.name.strip(), "email": body.email,
              "is_active": body.is_active, "updated_at": datetime.now(timezone.utc)}
    if body.password:
        values["password_salt"], values["password_hash"] = _hash_password(body.password)
    ref.update(values)
    return _public_user(ref.get())


@users_router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user(user_id: str, db: firestore.Client = Depends(get_db)) -> None:
    ref = db.collection("app_users").document(user_id)
    if not ref.get().exists:
        raise HTTPException(status_code=404, detail="User not found.")
    ref.delete()
    return None
