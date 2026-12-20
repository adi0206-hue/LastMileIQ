"""Order and CSV import Pydantic schemas."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel


class OrderCreateRequest(BaseModel):
    """Payload for POST /api/orders (domain validation enforced in validation.make_order)."""

    name: str
    contact: str
    address: str
    lat: float | str
    lng: float | str
    date: str
    slotStart: str
    sample: bool = False


class OrderImportRequest(BaseModel):
    """Payload for POST /api/orders/import."""

    csv: str
    sample: bool = False


class CsvRowErrorOut(BaseModel):
    """Per-row CSV validation or slot capacity error."""

    row: int
    error: str


class OrderImportResponse(BaseModel):
    """Summary response for POST /api/orders/import."""

    created: int
    orderIds: list[str]
    errors: list[CsvRowErrorOut]


class OrderOut(BaseModel):
    """Serialized order matching API_CONTRACT."""

    orderId: str
    name: str
    contact: str
    address: str
    lat: float
    lng: float
    date: str
    slotStart: str
    status: str
    risk: str
    riskScore: int | None
    riskReason: list[str]
    visibilityM: float | None = None
    forecastSource: str | None = None
    forecastFetchedAt: str | None = None
    riskExecutionMode: str | None = None
    failedAttempts: int
    customerConfirmed: bool
    incompleteAddress: bool = False
    agentId: str | None = None
    rescheduledAt: str | None = None
    hasActiveRescheduleToken: bool = False
    version: int
    isSample: bool
    createdAt: str
    updatedAt: str


class OrderCountsOut(BaseModel):
    """Daily summary counts."""

    total: int
    delivered: int
    highRisk: int = 0
    mediumRisk: int = 0
    lowRisk: int = 0
    unknownRisk: int = 0
    rescheduled: int = 0


class OrderListResponse(BaseModel):
    """Response for GET /api/orders."""

    items: list[OrderOut]
    counts: OrderCountsOut
    riskProvider: dict[str, Any] | None = None


class ErrorResponse(BaseModel):
    """Standard error payload."""

    error: str
    rows: list[dict[str, Any]] | None = None
