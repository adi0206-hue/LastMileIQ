"""Owner-only notification queue, reliability monitoring, and DLQ replay router."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from dependencies import get_registry, require_owner
from schemas.notification import (
    NotificationProcessResponse,
    NotificationReliabilityResponse,
    NotificationTestRequest,
)
from services.interfaces import AuthUser
from services.registry import ServiceRegistry
from validation import InputError

router = APIRouter(prefix="/api/notifications", tags=["notifications"])


@router.get("", response_model=NotificationReliabilityResponse)
async def get_notifications_status(
    limit: int = Query(default=50, ge=1, le=200),
    _user: AuthUser = Depends(require_owner),
    registry: ServiceRegistry = Depends(get_registry),
) -> dict:
    """Return active notification provider, outbox/local queue counts, DLQ items, and optional real AWS metrics."""
    return registry.notifications.get_reliability_status(limit=limit)


@router.post("/process", response_model=NotificationProcessResponse)
async def process_notifications(
    limit: int = Query(default=25, ge=1, le=100),
    _user: AuthUser = Depends(require_owner),
    registry: ServiceRegistry = Depends(get_registry),
) -> dict:
    """Recover any failed outbox publishes and process due local queue items."""
    return registry.notifications.process_pending(limit=limit)


@router.post("/test")
async def enqueue_test_notification(
    payload: NotificationTestRequest,
    _user: AuthUser = Depends(require_owner),
    registry: ServiceRegistry = Depends(get_registry),
) -> dict:
    """Enqueue a test notification. forceFail is honored only when ALLOW_DEMO_FORCED_FAILURE=true."""
    if payload.forceFail and not registry.settings.allow_demo_forced_failure:
        raise InputError("Demo forced failure is disabled (set ALLOW_DEMO_FORCED_FAILURE=true to test DLQ)")
    record = registry.notifications.notify(
        payload.eventType,
        {
            "orderId": payload.orderId,
            "risk": "high" if payload.eventType == "high_risk_detected" else None,
            "isTest": True,
        },
        force_fail=payload.forceFail,
    )
    return {
        "notification": record,
        "provider": registry.notifications.mode_label,
        "isAws": registry.notifications.is_aws,
        "isSimulated": registry.notifications.is_simulated,
    }


@router.post("/dlq/{dlq_id}/replay")
async def replay_local_dlq(
    dlq_id: str,
    _user: AuthUser = Depends(require_owner),
    registry: ServiceRegistry = Depends(get_registry),
) -> JSONResponse:
    """Move a local DLQ notification back to pending for reprocessing."""
    replayed = registry.notifications.replay_dlq(dlq_id)
    if not replayed:
        return JSONResponse(status_code=404, content={"error": "DLQ notification not found"})
    return JSONResponse(status_code=200, content={"notification": replayed})
