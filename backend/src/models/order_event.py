"""Audit and idempotency order event ORM model."""
from __future__ import annotations

from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from db import Base


class OrderEvent(Base):
    """Audit event log per order stored in 'order_events'."""

    __tablename__ = "order_events"

    order_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    type: Mapped[str] = mapped_column(String(48), nullable=False)
    actor: Mapped[str] = mapped_column(String(80), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    device_time: Mapped[str | None] = mapped_column(String(64), nullable=True)
    server_time: Mapped[str] = mapped_column(String(64), nullable=False)
