"""Owner-protected weather forecast and fog simulation router."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from dependencies import get_registry, require_owner
from schemas.weather import SimulateWeatherRequest, WeatherListResponse
from services.interfaces import AuthUser
from services.registry import ServiceRegistry

router = APIRouter(prefix="/api", tags=["weather"])


@router.get("/weather", response_model=WeatherListResponse)
async def get_weather(
    date: str | None = Query(default=None),
    locationCell: str | None = Query(default=None),
    refresh: bool = Query(default=False),
    _user: AuthUser = Depends(require_owner),
    registry: ServiceRegistry = Depends(get_registry),
) -> dict:
    """List cached/simulated forecasts, optionally refreshing live Open-Meteo data first."""
    return registry.weather.list_weather(
        day=date,
        location_cell_value=locationCell,
        refresh=refresh,
    )


@router.post("/weather/refresh")
async def refresh_weather(
    date: str | None = Query(default=None),
    _user: AuthUser = Depends(require_owner),
    registry: ServiceRegistry = Depends(get_registry),
) -> dict:
    """Trigger immediate Open-Meteo fetch and risk recalculation for pending orders."""
    return registry.weather.refresh_for_pending_orders(day=date)


@router.post("/simulate")
async def simulate_weather(
    payload: SimulateWeatherRequest,
    _user: AuthUser = Depends(require_owner),
    registry: ServiceRegistry = Depends(get_registry),
) -> dict:
    """Apply or clear a simulated fog visibility override and recalculate affected orders."""
    return registry.weather.simulate_weather(
        location_cell_value=payload.locationCell,
        lat=payload.lat,
        lng=payload.lng,
        hour=payload.hour,
        date=payload.date,
        slot_start=payload.slotStart,
        visibility_m=payload.visibilityM,
        clear=payload.clear,
    )
