"""Health and adapter status schemas."""
from __future__ import annotations

from pydantic import BaseModel


class AdapterStateOut(BaseModel):
    """Reports active implementation and whether real AWS integration is active."""

    backend: str
    isAws: bool
    isSimulated: bool = False


class HealthResponse(BaseModel):
    """Response for GET /api/health."""

    status: str
    mode: str
    adapters: dict[str, AdapterStateOut]
    awsEnabled: dict[str, bool]
    timestamp: str
