from pydantic import BaseModel
from fastapi import APIRouter

from app.security import create_admin_session_token, validate_admin_credentials


router = APIRouter(prefix="/admin/auth", tags=["Admin Auth"])


class AdminLoginRequest(BaseModel):
    username: str
    password: str


class AdminLoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_at: int


@router.post("/login", response_model=AdminLoginResponse)
def login_admin(body: AdminLoginRequest) -> AdminLoginResponse:
    validate_admin_credentials(body.username, body.password)
    token, expires_at = create_admin_session_token()
    return AdminLoginResponse(access_token=token, expires_at=expires_at)
