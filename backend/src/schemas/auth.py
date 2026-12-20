"""Authentication Pydantic schemas."""
from __future__ import annotations

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    """Credentials payload for POST /api/auth/login."""

    username: str = Field(..., min_length=1, max_length=80)
    password: str = Field(..., min_length=1, max_length=200)


class UserOut(BaseModel):
    """Authenticated user public representation."""

    id: str
    username: str
    displayName: str
    role: str
    authMode: str


class LoginResponse(BaseModel):
    """Bearer token and user identity returned on sign-in."""

    token: str
    user: UserOut


class MeResponse(BaseModel):
    """Current authenticated user response."""

    user: UserOut


class LogoutResponse(BaseModel):
    """Sign-out confirmation response."""

    ok: bool = True
