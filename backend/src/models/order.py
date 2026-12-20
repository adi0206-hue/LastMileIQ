"""Order ORM model matching the shared API_CONTRACT schema."""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import Boolean, Float, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from db import Base


class Order(Base):
    """Delivery order entity stored in the 'orders' table."""

    __tablename__ = "orders"
    __table_args__ = (
        Index("ix_orders_date_slot", "date", "slot_start"),
        Index("ix_orders_agent_date", "agent_id", "date"),
    )

    order_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    contact: Mapped[str] = mapped_column(String(25), nullable=False)
    address: Mapped[str] = mapped_column(String(300), nullable=False)
    lat: Mapped[float] = mapped_column(Float, nullable=False)
    lng: Mapped[float] = mapped_column(Float, nullable=False)
    date: Mapped[str] = mapped_column(String(10), nullable=False)
    slot_start: Mapped[str] = mapped_column(String(5), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    risk: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown")
    risk_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    risk_reason: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    visibility_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    risk_execution_mode: Mapped[str | None] = mapped_column(String(32), nullable=True)
    failed_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    customer_confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_sample: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    agent_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reschedule_token_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    token_expiry: Mapped[str | None] = mapped_column(String(64), nullable=True)
    incomplete_address: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    rescheduled_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    forecast_fetched_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    forecast_source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(64), nullable=False)

    def to_dict(self) -> dict[str, Any]:
        """Serialize ORM row to the shared camelCase API contract dict."""
        try:
            reasons = json.loads(self.risk_reason) if self.risk_reason else []
        except ValueError:
            reasons = []
        return {
            "orderId": self.order_id,
            "name": self.name,
            "contact": self.contact,
            "address": self.address,
            "lat": round(float(self.lat), 6),
            "lng": round(float(self.lng), 6),
            "date": self.date,
            "slotStart": self.slot_start,
            "status": self.status,
            "risk": self.risk,
            "riskScore": self.risk_score,
            "riskReason": reasons,
            "visibilityM": self.visibility_m,
            "forecastSource": self.forecast_source,
            "forecastFetchedAt": self.forecast_fetched_at,
            "riskExecutionMode": self.risk_execution_mode,
            "failedAttempts": self.failed_attempts,
            "customerConfirmed": self.customer_confirmed,
            "incompleteAddress": self.incomplete_address,
            "agentId": self.agent_id,
            "rescheduledAt": self.rescheduled_at,
            "hasActiveRescheduleToken": bool(self.reschedule_token_hash),
            "version": self.version,
            "isSample": self.is_sample,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
        }
