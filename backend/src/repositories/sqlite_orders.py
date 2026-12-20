"""SQLite + SQLAlchemy order repository with transactional slot booking and rescheduling."""
from __future__ import annotations

import hmac
import json
import threading
from datetime import datetime, timezone
from typing import Any, Callable
from uuid import uuid4

from sqlalchemy import case, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, sessionmaker

from models import Order, OrderEvent, Slot
from repositories.interfaces import (
    ConcurrencyConflict,
    ExpiredRescheduleToken,
    InvalidRescheduleState,
    InvalidRescheduleToken,
    OrderNotFound,
    OrderRepositoryInterface,
)
from repository import SlotFull


_VALID_AGENT_TRANSITIONS: dict[tuple[str, str], str] = {
    ("pending", "dispatch"): "dispatched",
    ("pending", "deliver"): "delivered",
    ("pending", "fail"): "failed",
    ("dispatched", "deliver"): "delivered",
    ("dispatched", "fail"): "failed",
}


class SQLiteOrderRepository(OrderRepositoryInterface):
    """Local SQLite persistence implementation matching DynamoDB transaction semantics."""

    mode_label = "sqlite"
    is_aws = False

    def __init__(self, session_factory: sessionmaker[Session], default_capacity: int = 8) -> None:
        self.session_factory = session_factory
        self.capacity = default_capacity
        self._tx_lock = threading.Lock()

    def create(self, order: dict[str, Any], actor: str) -> dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        order_row = Order(
            order_id=order["orderId"],
            name=order["name"],
            contact=order["contact"],
            address=order["address"],
            lat=float(order["lat"]),
            lng=float(order["lng"]),
            date=order["date"],
            slot_start=order["slotStart"],
            status=order.get("status", "pending"),
            risk=order.get("risk", "unknown"),
            risk_score=order.get("riskScore"),
            risk_reason=json.dumps(order.get("riskReason") or []),
            visibility_m=order.get("visibilityM"),
            forecast_source=order.get("forecastSource"),
            forecast_fetched_at=order.get("forecastFetchedAt"),
            risk_execution_mode=order.get("riskExecutionMode"),
            failed_attempts=int(order.get("failedAttempts", 0)),
            customer_confirmed=bool(order.get("customerConfirmed", False)),
            incomplete_address=bool(order.get("incompleteAddress", False)),
            version=int(order.get("version", 1)),
            is_sample=bool(order.get("isSample", False)),
            created_at=order.get("createdAt", now),
            updated_at=order.get("updatedAt", now),
        )
        event_row = OrderEvent(
            order_id=order["orderId"],
            event_id=str(uuid4()),
            type="created",
            actor=actor,
            device_time=None,
            server_time=now,
        )

        with self._tx_lock:
            with self.session_factory() as session, session.begin():
                slot_insert = (
                    sqlite_insert(Slot)
                    .values(
                        date=order["date"],
                        slot_start=order["slotStart"],
                        capacity=self.capacity,
                        booked=0,
                    )
                    .on_conflict_do_nothing(index_elements=["date", "slot_start"])
                )
                session.execute(slot_insert)

                slot_update = (
                    update(Slot)
                    .where(
                        Slot.date == order["date"],
                        Slot.slot_start == order["slotStart"],
                        Slot.booked < Slot.capacity,
                    )
                    .values(booked=Slot.booked + 1)
                )
                result = session.execute(slot_update)
                if result.rowcount != 1:
                    raise SlotFull("Selected slot is full")

                session.add(order_row)
                session.add(event_row)

        return order_row.to_dict()

    def get(self, order_id: str) -> dict[str, Any] | None:
        with self.session_factory() as session:
            row = session.get(Order, order_id)
            return row.to_dict() if row else None

    def get_reschedule_record(self, order_id: str) -> dict[str, Any] | None:
        with self.session_factory() as session:
            row = session.get(Order, order_id)
            if not row:
                return None
            data = row.to_dict()
            data["rescheduleTokenHash"] = row.reschedule_token_hash
            data["tokenExpiry"] = row.token_expiry
            return data

    def set_reschedule_token(
        self,
        order_id: str,
        token_hash: str,
        token_expiry: str,
        actor: str,
    ) -> dict[str, Any] | None:
        now = datetime.now(timezone.utc).isoformat()
        with self._tx_lock:
            with self.session_factory() as session, session.begin():
                row = session.get(Order, order_id)
                if not row:
                    return None
                row.reschedule_token_hash = token_hash
                row.token_expiry = token_expiry
                row.updated_at = now
                session.add(
                    OrderEvent(
                        order_id=order_id,
                        event_id=str(uuid4()),
                        type="reschedule_link_issued",
                        actor=actor,
                        reason=f"expires={token_expiry}",
                        device_time=None,
                        server_time=now,
                    )
                )
                return row.to_dict()

    def apply_reschedule_transaction(
        self,
        *,
        order_id: str,
        token_hash_provided: str,
        now_iso: str,
        action: str,
        new_date: str | None,
        new_slot_start: str | None,
        new_address: str | None,
        new_lat: float | None,
        new_lng: float | None,
        risk_evaluator: Callable[[dict[str, Any]], tuple[dict[str, Any], dict[str, Any]]],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        with self._tx_lock:
            with self.session_factory() as session, session.begin():
                row = session.get(Order, order_id)
                if not row:
                    raise OrderNotFound("Order not found")
                if row.status not in {"pending", "failed"}:
                    raise InvalidRescheduleState("Only pending or failed orders can be updated")
                if not row.reschedule_token_hash or not hmac.compare_digest(
                    row.reschedule_token_hash, token_hash_provided
                ):
                    raise InvalidRescheduleToken("Invalid or already used reschedule token")
                if not row.token_expiry or datetime.fromisoformat(row.token_expiry) < datetime.fromisoformat(now_iso):
                    raise ExpiredRescheduleToken("Reschedule link has expired")

                expected_version = row.version
                old_date = row.date
                old_slot_start = row.slot_start
                event_reasons: list[str] = []

                if action == "reschedule":
                    assert new_date and new_slot_start
                    slot_insert = (
                        sqlite_insert(Slot)
                        .values(
                            date=new_date,
                            slot_start=new_slot_start,
                            capacity=self.capacity,
                            booked=0,
                        )
                        .on_conflict_do_nothing(index_elements=["date", "slot_start"])
                    )
                    session.execute(slot_insert)

                    reserve_stmt = (
                        update(Slot)
                        .where(
                            Slot.date == new_date,
                            Slot.slot_start == new_slot_start,
                            Slot.booked < Slot.capacity,
                        )
                        .values(booked=Slot.booked + 1)
                    )
                    reserve_res = session.execute(reserve_stmt)
                    if reserve_res.rowcount != 1:
                        raise SlotFull("Selected slot is full")

                    release_stmt = (
                        update(Slot)
                        .where(Slot.date == old_date, Slot.slot_start == old_slot_start)
                        .values(
                            booked=case((Slot.booked > 0, Slot.booked - 1), else_=0)
                        )
                    )
                    session.execute(release_stmt)

                    row.date = new_date
                    row.slot_start = new_slot_start
                    row.status = "pending"
                    row.rescheduled_at = now_iso
                    row.customer_confirmed = True
                    event_type = "rescheduled"
                    event_reasons.append(f"{old_date} {old_slot_start} -> {new_date} {new_slot_start}")
                elif action == "confirm":
                    row.status = "pending"
                    row.customer_confirmed = True
                    event_type = "customer_confirmed"
                    event_reasons.append(f"confirmed {old_date} {old_slot_start}")
                else:
                    event_type = "address_corrected"

                if new_address is not None:
                    row.address = new_address
                    row.lat = float(new_lat)
                    row.lng = float(new_lng)
                    row.incomplete_address = False
                    event_reasons.append("address updated with verified coordinates")

                candidate = row.to_dict()
                risk_data, execution = risk_evaluator(candidate)
                execution_mode = execution.get("executedOn", "local")

                # Optimistic version-guarded update prevents stale concurrent overwrites.
                upd_stmt = (
                    update(Order)
                    .where(Order.order_id == order_id, Order.version == expected_version)
                    .values(
                        date=row.date,
                        slot_start=row.slot_start,
                        status=row.status,
                        address=row.address,
                        lat=row.lat,
                        lng=row.lng,
                        incomplete_address=row.incomplete_address,
                        customer_confirmed=row.customer_confirmed,
                        rescheduled_at=row.rescheduled_at,
                        reschedule_token_hash=None,
                        token_expiry=None,
                        risk=risk_data["risk"],
                        risk_score=risk_data["riskScore"],
                        risk_reason=json.dumps(risk_data.get("riskReason") or []),
                        visibility_m=risk_data.get("visibilityM"),
                        forecast_source=risk_data.get("forecastSource"),
                        forecast_fetched_at=risk_data.get("forecastFetchedAt"),
                        risk_execution_mode=execution_mode,
                        version=expected_version + 1,
                        updated_at=now_iso,
                    )
                )
                upd_res = session.execute(upd_stmt)
                if upd_res.rowcount != 1:
                    raise ConcurrencyConflict("Order was updated concurrently; please refresh")

                session.add(
                    OrderEvent(
                        order_id=order_id,
                        event_id=str(uuid4()),
                        type=event_type,
                        actor=f"customer:{order_id}",
                        reason="; ".join(event_reasons)[:120] if event_reasons else None,
                        device_time=None,
                        server_time=now_iso,
                    )
                )
                session.flush()
                session.expire(row)
                updated_row = session.get(Order, order_id)
                return updated_row.to_dict(), execution

    def list_by_date(self, day: str) -> list[dict[str, Any]]:
        with self.session_factory() as session:
            stmt = (
                select(Order)
                .where(Order.date == day)
                .order_by(Order.slot_start.asc(), Order.order_id.asc())
            )
            return [row.to_dict() for row in session.scalars(stmt).all()]

    def list_pending(self, day: str | None = None) -> list[dict[str, Any]]:
        with self.session_factory() as session:
            stmt = select(Order).where(Order.status == "pending")
            if day:
                stmt = stmt.where(Order.date == day)
            stmt = stmt.order_by(Order.date.asc(), Order.slot_start.asc(), Order.order_id.asc())
            return [row.to_dict() for row in session.scalars(stmt).all()]

    def assign_agent(self, order_id: str, agent_id: str, actor: str) -> dict[str, Any] | None:
        now = datetime.now(timezone.utc).isoformat()
        with self._tx_lock:
            with self.session_factory() as session, session.begin():
                row = session.get(Order, order_id)
                if not row:
                    return None
                row.agent_id = agent_id
                row.version += 1
                row.updated_at = now
                session.add(
                    OrderEvent(
                        order_id=order_id,
                        event_id=str(uuid4()),
                        type="assigned",
                        actor=actor,
                        reason=f"agent={agent_id}",
                        device_time=None,
                        server_time=now,
                    )
                )
                return row.to_dict()

    def list_by_agent(self, agent_id: str, day: str | None = None) -> list[dict[str, Any]]:
        with self.session_factory() as session:
            stmt = select(Order).where(Order.agent_id == agent_id)
            if day:
                stmt = stmt.where(Order.date == day)
            stmt = stmt.order_by(Order.date.asc(), Order.slot_start.asc(), Order.order_id.asc())
            return [row.to_dict() for row in session.scalars(stmt).all()]

    def apply_agent_sync_event(
        self,
        *,
        agent_id: str,
        event_id: str,
        order_id: str,
        expected_version: int,
        action: str,
        reason: str | None,
        device_time: str,
        now_iso: str,
        risk_evaluator: Callable[[dict[str, Any]], tuple[dict[str, Any], dict[str, Any]]],
        token_issuer: Callable[[], tuple[str, str, str]],
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        with self._tx_lock:
            with self.session_factory() as session, session.begin():
                row = session.get(Order, order_id)
                if not row:
                    return (
                        {
                            "eventId": event_id,
                            "orderId": order_id,
                            "outcome": "rejected",
                            "error": "Order not found",
                        },
                        None,
                    )

                if row.agent_id != agent_id:
                    return (
                        {
                            "eventId": event_id,
                            "orderId": order_id,
                            "outcome": "rejected",
                            "currentVersion": row.version,
                            "error": "Order is not assigned to this agent",
                        },
                        None,
                    )

                existing_event = session.get(OrderEvent, {"order_id": order_id, "event_id": event_id})
                if existing_event is not None:
                    return (
                        {
                            "eventId": event_id,
                            "orderId": order_id,
                            "outcome": "duplicate",
                            "currentVersion": row.version,
                            "order": row.to_dict(),
                        },
                        None,
                    )

                if row.version != expected_version:
                    return (
                        {
                            "eventId": event_id,
                            "orderId": order_id,
                            "outcome": "conflict",
                            "currentVersion": row.version,
                            "error": f"Expected version {expected_version}, server version is {row.version}",
                            "order": row.to_dict(),
                        },
                        None,
                    )

                new_status = _VALID_AGENT_TRANSITIONS.get((row.status, action))
                if not new_status:
                    return (
                        {
                            "eventId": event_id,
                            "orderId": order_id,
                            "outcome": "rejected",
                            "currentVersion": row.version,
                            "error": f"Invalid transition: cannot apply '{action}' from status '{row.status}'",
                        },
                        None,
                    )

                new_failed_attempts = row.failed_attempts
                new_incomplete_address = row.incomplete_address
                raw_token: str | None = None
                token_hash = row.reschedule_token_hash
                token_expiry = row.token_expiry

                if new_status == "failed":
                    new_failed_attempts += 1
                    if reason == "incorrect_address":
                        new_incomplete_address = True
                    raw_token, token_hash, token_expiry = token_issuer()

                candidate = row.to_dict()
                candidate["status"] = new_status
                candidate["failedAttempts"] = new_failed_attempts
                candidate["incompleteAddress"] = new_incomplete_address

                risk_data, execution = risk_evaluator(candidate)
                execution_mode = execution.get("executedOn", "local")

                upd_stmt = (
                    update(Order)
                    .where(Order.order_id == order_id, Order.version == expected_version)
                    .values(
                        status=new_status,
                        failed_attempts=new_failed_attempts,
                        incomplete_address=new_incomplete_address,
                        reschedule_token_hash=token_hash,
                        token_expiry=token_expiry,
                        risk=risk_data["risk"],
                        risk_score=risk_data["riskScore"],
                        risk_reason=json.dumps(risk_data.get("riskReason") or []),
                        visibility_m=risk_data.get("visibilityM"),
                        forecast_source=risk_data.get("forecastSource"),
                        forecast_fetched_at=risk_data.get("forecastFetchedAt"),
                        risk_execution_mode=execution_mode,
                        version=expected_version + 1,
                        updated_at=now_iso,
                    )
                )
                upd_res = session.execute(upd_stmt)
                if upd_res.rowcount != 1:
                    return (
                        {
                            "eventId": event_id,
                            "orderId": order_id,
                            "outcome": "conflict",
                            "currentVersion": row.version,
                            "error": "Concurrent update conflict",
                        },
                        None,
                    )

                session.add(
                    OrderEvent(
                        order_id=order_id,
                        event_id=event_id,
                        type=f"status_{new_status}",
                        actor=f"agent:{agent_id}",
                        reason=reason,
                        device_time=device_time,
                        server_time=now_iso,
                    )
                )
                session.flush()
                session.expire(row)
                updated_row = session.get(Order, order_id)
                result_item: dict[str, Any] = {
                    "eventId": event_id,
                    "orderId": order_id,
                    "outcome": "applied",
                    "currentVersion": updated_row.version,
                    "order": updated_row.to_dict(),
                    "rescheduleOffered": new_status == "failed",
                }
                if new_status == "failed" and raw_token and token_expiry:
                    result_item["rescheduleUrl"] = f"/reschedule/{order_id}?token={raw_token}"
                    result_item["rescheduleExpiresAt"] = token_expiry
                return result_item, execution

    def update_risk(
        self,
        order_id: str,
        risk_data: dict[str, Any],
        execution_mode: str,
    ) -> dict[str, Any] | None:
        now = datetime.now(timezone.utc).isoformat()
        with self._tx_lock:
            with self.session_factory() as session, session.begin():
                row = session.get(Order, order_id)
                if not row:
                    return None
                row.risk = risk_data["risk"]
                row.risk_score = risk_data["riskScore"]
                row.risk_reason = json.dumps(risk_data.get("riskReason") or [])
                row.visibility_m = risk_data.get("visibilityM")
                row.forecast_source = risk_data.get("forecastSource")
                row.forecast_fetched_at = risk_data.get("forecastFetchedAt")
                row.risk_execution_mode = execution_mode
                row.updated_at = now
                return row.to_dict()

    def list_events(self, order_id: str) -> list[dict[str, Any]]:
        with self.session_factory() as session:
            stmt = (
                select(OrderEvent)
                .where(OrderEvent.order_id == order_id)
                .order_by(OrderEvent.server_time.asc())
            )
            return [
                {
                    "orderId": row.order_id,
                    "eventId": row.event_id,
                    "type": row.type,
                    "actor": row.actor,
                    "reason": row.reason,
                    "deviceTime": row.device_time,
                    "serverTime": row.server_time,
                }
                for row in session.scalars(stmt).all()
            ]

    def get_slot(self, day: str, slot_start: str) -> dict[str, Any] | None:
        with self.session_factory() as session:
            row = session.get(Slot, {"date": day, "slot_start": slot_start})
            if not row:
                return None
            return {
                "date": row.date,
                "slotStart": row.slot_start,
                "capacity": row.capacity,
                "booked": row.booked,
            }

    def list_slots_for_dates(self, dates: list[str]) -> dict[tuple[str, str], dict[str, Any]]:
        if not dates:
            return {}
        with self.session_factory() as session:
            stmt = select(Slot).where(Slot.date.in_(dates))
            return {
                (row.date, row.slot_start): {
                    "date": row.date,
                    "slotStart": row.slot_start,
                    "capacity": row.capacity,
                    "booked": row.booked,
                }
                for row in session.scalars(stmt).all()
            }
