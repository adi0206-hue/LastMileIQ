"""Owner assignment and delivery agent offline synchronization router."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status

from dependencies import get_current_user, get_registry, require_owner
from schemas.agent import (
    AgentListResponse,
    AgentOrdersResponse,
    AssignAgentRequest,
    SyncRequest,
    SyncResponse,
)
from schemas.order import OrderOut
from services.interfaces import AuthUser
from services.registry import ServiceRegistry

router = APIRouter(prefix="/api", tags=["agent-sync"])


def require_agent(user: AuthUser = Depends(get_current_user)) -> AuthUser:
    """Restrict agent delivery and sync endpoints strictly to authenticated agents."""
    if user.role != "agent":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Agent access required")
    return user


@router.get("/agents", response_model=AgentListResponse)
async def list_agents(
    _user: AuthUser = Depends(require_owner),
    registry: ServiceRegistry = Depends(get_registry),
) -> dict:
    """Owner-only directory of active delivery agents for assignment."""
    return {"agents": registry.agent.list_agents()}


@router.post("/orders/{order_id}/assign", response_model=OrderOut)
async def assign_order_to_agent(
    order_id: str,
    payload: AssignAgentRequest,
    user: AuthUser = Depends(require_owner),
    registry: ServiceRegistry = Depends(get_registry),
) -> dict:
    """Owner-only endpoint assigning an order to a delivery agent."""
    return registry.agent.assign_order(
        order_id,
        agent_id=payload.agentId,
        agent_username=payload.agentUsername,
        actor_id=user.id,
    )


@router.get("/agent/orders", response_model=AgentOrdersResponse)
async def list_assigned_orders(
    date: str | None = Query(default=None),
    user: AuthUser = Depends(require_agent),
    registry: ServiceRegistry = Depends(get_registry),
) -> dict:
    """Return only deliveries assigned to the authenticated agent."""
    return registry.agent.list_agent_orders(user.id, raw_date=date)


@router.post("/sync", response_model=SyncResponse)
async def sync_agent_events(
    payload: SyncRequest,
    user: AuthUser = Depends(require_agent),
    registry: ServiceRegistry = Depends(get_registry),
) -> dict:
    """Process ordered offline device events with deduplication and optimistic concurrency."""
    return registry.agent.sync_events(user.id, payload.events)
