"""Delivery agent assignment and offline synchronization Pydantic schemas."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class AssignAgentRequest(BaseModel):
    """Owner payload to assign an order to a delivery agent."""

    agentId: str | None = None
    agentUsername: str | None = None


class AgentOut(BaseModel):
    """Agent directory entry for owner assignment."""

    id: str
    username: str
    displayName: str


class AgentListResponse(BaseModel):
    """List of active delivery agents."""

    agents: list[AgentOut]


class AgentOrdersResponse(BaseModel):
    """Assigned orders returned by GET /api/agent/orders."""

    items: list[dict[str, Any]]
    counts: dict[str, int]


class SyncEventIn(BaseModel):
    """Single offline synchronization event."""

    eventId: str = Field(..., min_length=1, max_length=64)
    orderId: str = Field(..., min_length=1, max_length=64)
    expectedVersion: int = Field(..., ge=1)
    action: str = Field(..., min_length=1, max_length=32)
    reason: str | None = None
    deviceTime: str = Field(..., min_length=1, max_length=64)


class SyncRequest(BaseModel):
    """Ordered batch of offline device events for POST /api/sync."""

    events: list[SyncEventIn] = Field(..., min_length=1, max_length=100)


class SyncEventResultOut(BaseModel):
    """Deterministic per-event outcome from POST /api/sync."""

    eventId: str
    orderId: str
    outcome: Literal["applied", "duplicate", "conflict", "rejected"]
    currentVersion: int | None = None
    error: str | None = None
    order: dict[str, Any] | None = None
    rescheduleOffered: bool = False
    rescheduleUrl: str | None = None
    rescheduleExpiresAt: str | None = None


class SyncResponse(BaseModel):
    """Summary and per-event results for POST /api/sync."""

    results: list[SyncEventResultOut]
    summary: dict[str, int]
    riskExecution: dict[str, Any] | None = None
