"""Health and adapter status router."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends

from dependencies import get_registry
from schemas.health import HealthResponse
from services.registry import ServiceRegistry

router = APIRouter(prefix="/api", tags=["health"])


@router.get("/health", response_model=HealthResponse)
async def health(registry: ServiceRegistry = Depends(get_registry)) -> dict:
    """Return service health and active local/AWS adapter status."""
    return {
        "status": "ok",
        **registry.status_summary(),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
