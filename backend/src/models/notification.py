"""Durable outbox, local notification queue, local DLQ, and HTTP idempotency ORM models."""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import Boolean, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from db import Base


class Notification(Base):
    """Durable notification outbox and local delivery queue entry."""

    __tablename__ = "notifications"
    __table_args__ = (
        Index("ix_notifications_status_retry", "delivery_status", "next_retry_at"),
        Index("ix_notifications_publish_status", "publish_status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(48), nullable=False)
    order_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    dedupe_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(String(24), nullable=False, default="local")
    publish_status: Mapped[str] = mapped_column(String(24), nullable=False, default="outbox_pending")
    delivery_status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    next_retry_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    sqs_message_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    sns_message_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    force_fail: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(64), nullable=False)
    delivered_at: Mapped[str | None] = mapped_column(String(64), nullable=True)

    def to_dict(self) -> dict[str, Any]:
        try:
            payload = json.loads(self.payload_json)
        except ValueError:
            payload = {}
        return {
            "id": self.id,
            "eventType": self.event_type,
            "orderId": self.order_id,
            "dedupeKey": self.dedupe_key,
            "payload": payload,
            "provider": self.provider,
            "publishStatus": self.publish_status,
            "deliveryStatus": self.delivery_status,
            "attempts": self.attempts,
            "maxAttempts": self.max_attempts,
            "nextRetryAt": self.next_retry_at,
            "lastError": self.last_error,
            "sqsMessageId": self.sqs_message_id,
            "snsMessageId": self.sns_message_id,
            "isSimulated": self.is_simulated,
            "forceFail": self.force_fail,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
            "deliveredAt": self.delivered_at,
        }


class NotificationDLQ(Base):
    """Local dead-letter queue storing notifications exhausted after max retry attempts."""

    __tablename__ = "notification_dlq"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    notification_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    event_type: Mapped[str] = mapped_column(String(48), nullable=False)
    order_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    dedupe_key: Mapped[str] = mapped_column(String(128), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="local_dlq")
    moved_at: Mapped[str] = mapped_column(String(64), nullable=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "notificationId": self.notification_id,
            "eventType": self.event_type,
            "orderId": self.order_id,
            "dedupeKey": self.dedupe_key,
            "attempts": self.attempts,
            "lastError": self.last_error,
            "source": self.source,
            "isSimulated": True,
            "movedAt": self.moved_at,
        }


class IdempotencyRecord(Base):
    """Durable HTTP idempotency record keyed by (owner_id, route_key, idempotency_key)."""

    __tablename__ = "idempotency_keys"

    owner_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    route_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    response_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False)
