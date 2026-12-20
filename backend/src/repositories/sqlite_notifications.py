"""SQLite + SQLAlchemy repositories for durable notification outbox/DLQ and idempotency keys."""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, sessionmaker

from models.notification import IdempotencyRecord, Notification, NotificationDLQ
from repositories.interfaces import IdempotencyRepositoryInterface, NotificationRepositoryInterface


class SQLiteNotificationRepository(NotificationRepositoryInterface):
    """Persistent SQLite outbox, local retry queue, and local dead-letter queue."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self.session_factory = session_factory
        self._lock = threading.Lock()

    def enqueue_outbox(
        self,
        *,
        event_type: str,
        order_id: str | None,
        dedupe_key: str,
        payload: dict[str, Any],
        provider: str,
        is_simulated: bool,
        max_attempts: int = 3,
        force_fail: bool = False,
    ) -> tuple[dict[str, Any], bool]:
        now = datetime.now(timezone.utc).isoformat()
        new_id = str(uuid4())
        with self._lock:
            with self.session_factory() as session, session.begin():
                existing = session.scalar(select(Notification).where(Notification.dedupe_key == dedupe_key))
                if existing is not None:
                    return existing.to_dict(), False

                row = Notification(
                    id=new_id,
                    event_type=event_type,
                    order_id=order_id,
                    dedupe_key=dedupe_key,
                    payload_json=json.dumps(payload),
                    provider=provider,
                    publish_status="outbox_pending",
                    delivery_status="pending",
                    attempts=0,
                    max_attempts=max_attempts,
                    next_retry_at=now,
                    last_error=None,
                    sqs_message_id=None,
                    sns_message_id=None,
                    is_simulated=is_simulated,
                    force_fail=force_fail,
                    created_at=now,
                    updated_at=now,
                    delivered_at=None,
                )
                session.add(row)
                session.flush()
                return row.to_dict(), True

    def mark_published(
        self,
        notification_id: str,
        *,
        provider: str,
        is_simulated: bool,
        sqs_message_id: str | None = None,
    ) -> dict[str, Any] | None:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            with self.session_factory() as session, session.begin():
                row = session.get(Notification, notification_id)
                if not row:
                    return None
                row.provider = provider
                row.is_simulated = is_simulated
                row.publish_status = "enqueued"
                row.last_error = None
                if sqs_message_id:
                    row.sqs_message_id = sqs_message_id
                    # Handed off to real AWS SQS worker; delivery occurs asynchronously in Lambda.
                    row.delivery_status = "enqueued_sqs"
                row.updated_at = now
                return row.to_dict()

    def mark_publish_failed(self, notification_id: str, error: str) -> dict[str, Any] | None:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            with self.session_factory() as session, session.begin():
                row = session.get(Notification, notification_id)
                if not row:
                    return None
                row.publish_status = "publish_failed"
                row.last_error = error[:500]
                row.updated_at = now
                return row.to_dict()

    def list_outbox_recoverable(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.session_factory() as session:
            stmt = (
                select(Notification)
                .where(Notification.publish_status.in_(["outbox_pending", "publish_failed"]))
                .order_by(Notification.created_at.asc())
                .limit(limit)
            )
            return [row.to_dict() for row in session.scalars(stmt).all()]

    def claim_due_local_notifications(self, now_iso: str, limit: int = 25) -> list[dict[str, Any]]:
        with self._lock:
            with self.session_factory() as session, session.begin():
                stmt = (
                    select(Notification)
                    .where(
                        Notification.provider == "local",
                        Notification.publish_status == "enqueued",
                        Notification.delivery_status.in_(["pending", "retrying"]),
                        (Notification.next_retry_at.is_(None)) | (Notification.next_retry_at <= now_iso),
                    )
                    .order_by(Notification.created_at.asc())
                    .limit(limit)
                )
                rows = list(session.scalars(stmt).all())
                for row in rows:
                    row.delivery_status = "processing"
                    row.updated_at = now_iso
                return [row.to_dict() for row in rows]

    def mark_local_succeeded(self, notification_id: str, delivered_at: str) -> dict[str, Any] | None:
        with self._lock:
            with self.session_factory() as session, session.begin():
                row = session.get(Notification, notification_id)
                if not row:
                    return None
                row.attempts += 1
                row.delivery_status = "successful"
                row.last_error = None
                row.next_retry_at = None
                row.delivered_at = delivered_at
                row.updated_at = delivered_at
                return row.to_dict()

    def record_local_failure(
        self,
        notification_id: str,
        *,
        error: str,
        retry_delay_seconds: int,
        now_dt: datetime,
    ) -> dict[str, Any] | None:
        now_iso = now_dt.isoformat()
        with self._lock:
            with self.session_factory() as session, session.begin():
                row = session.get(Notification, notification_id)
                if not row:
                    return None
                row.attempts += 1
                row.last_error = error[:500]
                row.updated_at = now_iso

                if row.attempts >= row.max_attempts:
                    row.delivery_status = "failed"
                    row.next_retry_at = None
                    existing_dlq = session.scalar(
                        select(NotificationDLQ).where(NotificationDLQ.notification_id == row.id)
                    )
                    if existing_dlq is None:
                        session.add(
                            NotificationDLQ(
                                id=str(uuid4()),
                                notification_id=row.id,
                                event_type=row.event_type,
                                order_id=row.order_id,
                                dedupe_key=row.dedupe_key,
                                payload_json=row.payload_json,
                                attempts=row.attempts,
                                last_error=row.last_error,
                                source="local_dlq",
                                moved_at=now_iso,
                            )
                        )
                else:
                    row.delivery_status = "retrying"
                    row.next_retry_at = (now_dt + timedelta(seconds=retry_delay_seconds)).isoformat()
                return row.to_dict()

    def replay_dlq(self, dlq_id: str, now_iso: str) -> dict[str, Any] | None:
        with self._lock:
            with self.session_factory() as session, session.begin():
                dlq_row = session.get(NotificationDLQ, dlq_id)
                if not dlq_row:
                    return None
                notif = session.get(Notification, dlq_row.notification_id)
                if not notif:
                    return None
                notif.delivery_status = "pending"
                notif.attempts = 0
                notif.last_error = None
                notif.force_fail = False
                notif.next_retry_at = now_iso
                notif.updated_at = now_iso
                session.delete(dlq_row)
                return notif.to_dict()

    def get_summary(self, limit: int = 50) -> dict[str, Any]:
        with self.session_factory() as session:
            items = [
                row.to_dict()
                for row in session.scalars(
                    select(Notification).order_by(Notification.created_at.desc()).limit(limit)
                ).all()
            ]
            dlq_items = [
                row.to_dict()
                for row in session.scalars(
                    select(NotificationDLQ).order_by(NotificationDLQ.moved_at.desc()).limit(limit)
                ).all()
            ]
            status_rows = session.execute(
                select(Notification.delivery_status, func.count()).group_by(Notification.delivery_status)
            ).all()
            status_counts = {status: count for status, count in status_rows}
            outbox_failed = (
                session.scalar(
                    select(func.count()).select_from(Notification).where(
                        Notification.publish_status.in_(["outbox_pending", "publish_failed"])
                    )
                )
                or 0
            )
            dlq_count = session.scalar(select(func.count()).select_from(NotificationDLQ)) or 0
            return {
                "items": items,
                "dlqItems": dlq_items,
                "counts": {
                    "pending": status_counts.get("pending", 0),
                    "processing": status_counts.get("processing", 0),
                    "retrying": status_counts.get("retrying", 0),
                    "successful": status_counts.get("successful", 0),
                    "failed": status_counts.get("failed", 0),
                    "enqueuedSqs": status_counts.get("enqueued_sqs", 0),
                    "outboxRecoverable": outbox_failed,
                    "dlq": dlq_count,
                },
            }


class SQLiteIdempotencyRepository(IdempotencyRepositoryInterface):
    """Stores HTTP idempotency responses in SQLite keyed by owner + route + Idempotency-Key."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self.session_factory = session_factory

    def lookup(self, owner_id: str, route_key: str, idempotency_key: str) -> dict[str, Any] | None:
        with self.session_factory() as session:
            row = session.get(
                IdempotencyRecord,
                {
                    "owner_id": owner_id,
                    "route_key": route_key,
                    "idempotency_key": idempotency_key,
                },
            )
            if not row:
                return None
            return {
                "requestHash": row.request_hash,
                "statusCode": row.status_code,
                "responsePayload": json.loads(row.response_json),
                "createdAt": row.created_at,
            }

    def save_response(
        self,
        *,
        owner_id: str,
        route_key: str,
        idempotency_key: str,
        request_hash: str,
        status_code: int,
        response_payload: dict[str, Any],
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self.session_factory() as session, session.begin():
            stmt = (
                sqlite_insert(IdempotencyRecord)
                .values(
                    owner_id=owner_id,
                    route_key=route_key,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    status_code=status_code,
                    response_json=json.dumps(response_payload),
                    created_at=now,
                )
                .on_conflict_do_nothing(index_elements=["owner_id", "route_key", "idempotency_key"])
            )
            session.execute(stmt)
