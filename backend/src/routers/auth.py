"""Authentication router for local role-based login, logout, and session check."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from dependencies import extract_bearer_token, get_current_user, get_registry
from schemas.auth import LoginRequest, LoginResponse, LogoutResponse, MeResponse
from services.interfaces import AuthUser
from services.registry import ServiceRegistry

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login", response_model=LoginResponse)
async def login(
    payload: LoginRequest,
    registry: ServiceRegistry = Depends(get_registry),
) -> dict:
    """Authenticate username/password and return a signed bearer token."""
    token, user = registry.auth.authenticate(payload.username, payload.password)
    return {"token": token, "user": user.to_dict()}


@router.post("/logout", response_model=LogoutResponse)
async def logout(
    request: Request,
    registry: ServiceRegistry = Depends(get_registry),
) -> dict:
    """Invalidate the current bearer token if provided."""
    registry.auth.logout(extract_bearer_token(request))
    return {"ok": True}


@router.get("/me", response_model=MeResponse)
async def me(user: AuthUser = Depends(get_current_user)) -> dict:
    """Return the authenticated user's profile and role."""
    return {"user": user.to_dict()}
