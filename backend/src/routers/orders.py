"""Owner-protected orders router with Idempotency-Key support."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse

from dependencies import get_registry, require_owner
from schemas.order import OrderImportResponse, OrderListResponse, OrderOut
from services.interfaces import AuthUser
from services.registry import ServiceRegistry
from validation import InputError

router = APIRouter(prefix="/api/orders", tags=["orders"])


async def _json_dict(request: Request) -> dict:
    try:
        payload = await request.json()
    except Exception:
        raise InputError("Expected a valid JSON object") from None
    if not isinstance(payload, dict):
        raise InputError("Expected a valid JSON object")
    return payload


@router.post("", response_model=OrderOut, status_code=201)
async def create_order(
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    user: AuthUser = Depends(require_owner),
    registry: ServiceRegistry = Depends(get_registry),
) -> JSONResponse:
    """Create a single delivery order with atomic slot booking, audit event, and optional idempotency."""
    payload = await _json_dict(request)
    created, replayed = registry.orders.create_order(payload, user.id, idempotency_key=idempotency_key)
    headers = {"X-Idempotent-Replay": "true"} if replayed else {}
    return JSONResponse(status_code=201, content=created, headers=headers)


@router.post("/import", response_model=OrderImportResponse)
async def import_orders(
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    user: AuthUser = Depends(require_owner),
    registry: ServiceRegistry = Depends(get_registry),
) -> JSONResponse:
    """Validate and import up to 50 orders from a CSV payload with optional idempotency."""
    payload = await _json_dict(request)
    ok, result, replayed = registry.orders.import_csv(
        csv_text=payload.get("csv"),
        sample=payload.get("sample", False),
        actor_id=user.id,
        idempotency_key=idempotency_key,
    )
    headers = {"X-Idempotent-Replay": "true"} if replayed else {}
    return JSONResponse(status_code=200 if ok else 400, content=result, headers=headers)


@router.get("", response_model=OrderListResponse)
async def list_orders(
    date: str | None = Query(default=None),
    _user: AuthUser = Depends(require_owner),
    registry: ServiceRegistry = Depends(get_registry),
) -> dict:
    """List orders scheduled for a given YYYY-MM-DD date (Asia/Kolkata)."""
    return registry.orders.list_orders(date)


@router.get("/{order_id}", response_model=OrderOut)
async def get_order(
    order_id: str,
    _user: AuthUser = Depends(require_owner),
    registry: ServiceRegistry = Depends(get_registry),
) -> JSONResponse:
    """Fetch a single order by orderId."""
    order = registry.orders.get_order(order_id)
    if not order:
        return JSONResponse(status_code=404, content={"error": "Order not found"})
    return JSONResponse(status_code=200, content=order)
