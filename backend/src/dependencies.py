"""FastAPI dependency injection helpers for registry and role-based access control."""
from __future__ import annotations

from fastapi import Depends, HTTPException, Request, status

from services.interfaces import AuthenticationError, AuthUser
from services.registry import ServiceRegistry


def get_registry(request: Request) -> ServiceRegistry:
    """Resolve the active ServiceRegistry from FastAPI app state."""
    return request.app.state.registry


def extract_bearer_token(request: Request) -> str | None:
    """Extract bearer token from Authorization header if present."""
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        return None
    token = header[7:].strip()
    return token or None


def get_current_user(
    request: Request,
    registry: ServiceRegistry = Depends(get_registry),
) -> AuthUser:
    """Validate Bearer token and return the authenticated AuthUser."""
    token = extract_bearer_token(request)
    if not token:
        raise AuthenticationError("Missing bearer token")
    return registry.auth.verify_token(token)


def require_owner(user: AuthUser = Depends(get_current_user)) -> AuthUser:
    """Enforce owner role on backend endpoints."""
    if user.role != "owner":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Owner access required")
    return user


def require_agent_or_owner(user: AuthUser = Depends(get_current_user)) -> AuthUser:
    """Allow authenticated owner or agent users."""
    if user.role not in {"owner", "agent"}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Authorized role required")
    return user
