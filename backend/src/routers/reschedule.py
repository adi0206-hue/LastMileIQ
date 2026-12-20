"""Owner link generation and public token-validated customer rescheduling router."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from dependencies import get_registry, require_owner
from schemas.reschedule import (
    PublicOrderRescheduleOut,
    RescheduleActionRequest,
    RescheduleActionResponse,
    RescheduleLinkResponse,
)
from services.interfaces import AuthUser
from services.registry import ServiceRegistry

router = APIRouter(prefix="/api", tags=["reschedule"])


@router.post("/orders/{order_id}/reschedule-link", response_model=RescheduleLinkResponse)
async def create_reschedule_link(
    order_id: str,
    user: AuthUser = Depends(require_owner),
    registry: ServiceRegistry = Depends(get_registry),
) -> dict:
    """Owner-only endpoint generating an expiring reschedule link for a high-risk order."""
    return registry.reschedule.generate_link(order_id, user.id)


@router.get("/reschedule/{order_id}", response_model=PublicOrderRescheduleOut)
async def get_reschedule_options(
    order_id: str,
    token: str | None = Query(default=None),
    registry: ServiceRegistry = Depends(get_registry),
) -> dict:
    """Public customer endpoint returning whitelisted order info and recommended slots."""
    return registry.reschedule.get_public_view(order_id, token)


@router.post("/reschedule/{order_id}", response_model=RescheduleActionResponse)
async def submit_reschedule_action(
    order_id: str,
    payload: RescheduleActionRequest,
    registry: ServiceRegistry = Depends(get_registry),
) -> dict:
    """Public customer endpoint to confirm, reschedule, or correct address atomically."""
    return registry.reschedule.submit_action(order_id, payload)
