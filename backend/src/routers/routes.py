"""Owner-only weather-aware route optimization router."""
from __future__ import annotations

from fastapi import APIRouter, Depends

from dependencies import get_registry, require_owner
from schemas.route import RoutePlanRequest, RoutePlanResponse
from services.interfaces import AuthUser
from services.registry import ServiceRegistry
from validation import InputError

router = APIRouter(prefix="/api/routes", tags=["routes"])


@router.post("/plan", response_model=RoutePlanResponse)
async def plan_route(
    payload: RoutePlanRequest,
    _user: AuthUser = Depends(require_owner),
    registry: ServiceRegistry = Depends(get_registry),
) -> dict:
    """Plan an ordered, slot-preserving, weather-aware delivery route for one date and agent."""
    target_user = None
    if payload.agentId:
        target_user = registry.users_repo.get_by_id(payload.agentId.strip())
    elif payload.agentUsername:
        target_user = registry.users_repo.get_by_username(payload.agentUsername.strip())
    else:
        raise InputError("Provide agentId or agentUsername")

    if not target_user or not target_user.is_active or target_user.role != "agent":
        raise InputError("Target user must be an active delivery agent")

    depot_lat = (
        payload.depotLat if payload.depotLat is not None else registry.settings.default_depot_lat
    )
    depot_lng = (
        payload.depotLng if payload.depotLng is not None else registry.settings.default_depot_lng
    )

    return registry.routes.plan_route(
        day=payload.date,
        agent_id=target_user.id,
        agent_username=target_user.username,
        depot_lat=depot_lat,
        depot_lng=depot_lng,
        slot_duration_minutes=payload.slotDurationMinutes,
        average_speed_kmh=payload.averageSpeedKmh,
        service_minutes_per_stop=payload.serviceMinutesPerStop,
    )
