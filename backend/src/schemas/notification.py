"""Notification reliability monitoring and test Pydantic schemas."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class NotificationTestRequest(BaseModel):
    """Owner-only test notification payload (forceFail honored only when demo toggle is enabled)."""

    orderId: str | None = Field(default=None, max_length=64)
    eventType: str = Field(default="high_risk_detected", min_length=1, max_length=48)
    forceFail: bool = False


class NotificationProcessResponse(BaseModel):
    """Summary of outbox recovery and local worker batch processing."""

    provider: str
    isAws: bool
    isSimulated: bool
    outbox: dict[str, int]
    claimed: int | None = None
    succeeded: int | None = None
    retrying: int | None = None
    movedToDlq: int | None = None
    note: str | None = None


class NotificationReliabilityResponse(BaseModel):
    """Owner-only reliability status response distinguishing local simulation from real AWS."""

    provider: str
    backend: str
    isAws: bool
    isSimulated: bool
    label: str
    allowDemoForcedFailure: bool
    counts: dict[str, int]
    items: list[dict[str, Any]]
    dlqItems: list[dict[str, Any]]
    awsMetrics: dict[str, Any] | None = None
    awsMetricsNote: str | None = None
