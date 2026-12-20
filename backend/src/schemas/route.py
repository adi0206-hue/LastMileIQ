"""Weather-aware route optimization Pydantic schemas."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class RoutePlanRequest(BaseModel):
    """Owner request payload for POST /api/routes/plan."""

    date: str
    agentId: str | None = None
    agentUsername: str | None = None
    depotLat: float | None = None
    depotLng: float | None = None
    slotDurationMinutes: int = Field(default=120, ge=30, le=480)
    averageSpeedKmh: float = Field(default=25.0, gt=1.0, le=120.0)
    serviceMinutesPerStop: int = Field(default=6, ge=0, le=60)


class RouteStopOut(BaseModel):
    """Ordered delivery stop with leg distance, ETA estimate, fog delay, and warnings."""

    sequence: int
    orderId: str
    name: str
    address: str
    lat: float
    lng: float
    slotStart: str
    status: str
    risk: str
    riskScore: int | None = None
    visibilityM: float | None = None
    forecastSource: str | None = None
    legDistanceKm: float
    cumulativeDistanceKm: float
    estimatedTravelMinutes: float
    estimatedFogDelayMinutes: int
    estimatedArrivalTime: str
    lateRiskWarning: str | None = None


class RoutePlanResponse(BaseModel):
    """Planned delivery route response distinguishing straight-line vs road distance."""

    date: str
    agentId: str
    agentUsername: str
    depot: dict[str, float]
    source: str
    distanceType: str
    isAws: bool
    fallbackUsed: bool
    fallbackReason: str | None = None
    etaDisclaimer: str
    totalStops: int
    skippedInvalidStops: int = 0
    totalDistanceKm: float
    estimatedTravelMinutes: float
    estimatedFogDelayMinutes: int
    estimatedTotalMinutes: float
    orderedStops: list[RouteStopOut]
    warnings: list[str]
    algorithm: dict[str, Any]
