"""Customer rescheduling and slot recommendation Pydantic schemas."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class RescheduleLinkResponse(BaseModel):
    """Owner-only response when generating a customer reschedule link."""

    orderId: str
    token: str
    rescheduleUrl: str
    expiresAt: str


class SlotRecommendationOut(BaseModel):
    """Ranked eligible alternative delivery slot."""

    date: str
    slotStart: str
    hour: str
    remainingCapacity: int
    capacity: int
    booked: int
    visibilityM: float | None = None
    visibilityStatus: str
    forecastSource: str | None = None
    betterVisibility: bool
    reason: str


class PublicOrderRescheduleOut(BaseModel):
    """Minimal customer-safe order payload returned by GET /api/reschedule/{id}."""

    orderId: str
    customerName: str
    address: str
    lat: float
    lng: float
    date: str
    slotStart: str
    status: str
    risk: str
    riskScore: int | None = None
    riskReason: list[str]
    visibilityM: float | None = None
    forecastSource: str | None = None
    customerConfirmed: bool
    incompleteAddress: bool
    rescheduledAt: str | None = None
    version: int
    tokenExpiresAt: str
    recommendations: list[SlotRecommendationOut]


class RescheduleActionRequest(BaseModel):
    """Customer action payload for POST /api/reschedule/{id}."""

    token: str = Field(..., min_length=1, max_length=256)
    action: Literal["confirm", "reschedule", "correct_address"]
    newDate: str | None = None
    newSlotStart: str | None = None
    address: str | None = None
    lat: float | str | None = None
    lng: float | str | None = None


class RescheduleActionResponse(BaseModel):
    """Result returned after customer confirmation, reschedule, or address correction."""

    action: str
    order: dict[str, Any]
    riskExecution: dict[str, Any]
