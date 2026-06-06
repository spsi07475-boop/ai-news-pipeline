"""Shared API security dependencies."""

from fastapi import Header, HTTPException, status

from app.config import settings


def require_admin_api_key(
    x_api_key: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> None:
    """Require API key auth for admin routes when API_KEY is configured."""
    if not settings.api_key:
        return

    bearer_token = None
    if authorization and authorization.lower().startswith("bearer "):
        bearer_token = authorization[7:].strip()

    if x_api_key == settings.api_key or bearer_token == settings.api_key:
        return

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing admin API key.",
    )
