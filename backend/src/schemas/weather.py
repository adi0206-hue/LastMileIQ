"""Weather forecast and simulation Pydantic schemas."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class SimulateWeatherRequest(BaseModel):
    """Payload for POST /api/simulate (apply or clear fog visibility override)."""

    locationCell: str | None = None
    lat: float | None = None
    lng: float | None = None
    hour: str | None = None
    date: str | None = None
    slotStart: str | None = None
    visibilityM: float | None = Field(default=None, ge=0, le=50000)
    clear: bool = False


class ForecastOut(BaseModel):
    """Effective weather forecast entry returned by GET /api/weather."""

    locationCell: str
    hour: str
    visibilityM: float | None
    liveVisibilityM: float | None = None
    source: str
    isSimulated: bool
    isStale: bool
    fetchedAt: str
    liveFetchedAt: str | None = None
    ttl: int
    expiresAt: str | None = None


class WeatherListResponse(BaseModel):
    """Response for GET /api/weather."""

    forecasts: list[ForecastOut]
    count: int
    refresh: dict[str, Any] | None = None
    riskProvider: dict[str, Any]
