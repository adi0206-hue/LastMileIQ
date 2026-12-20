"""AWS DynamoDB order repository with transactional slot booking, rescheduling and agent sync.

Mirrors SQLiteOrderRepository semantics one-to-one so services behave identically in both modes.

Tables (see template.yaml):
* Orders      PK orderId; GSIs DateSlotIndex(date, slotStart), AgentDateIndex(agentId, date),
              StatusDateIndex(status, date)
* Slots       PK date, SK slotStart  (capacity / booked counters)
* OrderEvents PK orderId, SK eventId (audit log + agent-sync deduplication)
"""
from __future__ import annotations

import hmac
from datetime import datetime, timezone
from typing import Any, Callable
from uuid import uuid4

from repositories.dynamodb_common import (
    CANCELLED,
    CONDITION_FAILED,
    DynamoAccess,
    build_update,
    cancellation_codes,
    dec,
    error_code,
    from_dynamo,
)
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

_RISK_ATTRS = (
    "risk",
    "riskScore",
    "riskReason",
    "visibilityM",
    "forecastSource",
    "forecastFetchedAt",
)


def order_from_item(item: dict[str, Any], *, with_secret: bool = False) -> dict[str, Any]:
    """Normalise a raw DynamoDB order item into the shared camelCase API dict (never leaks token hash)."""
    d = from_dynamo(item)
    out: dict[str, Any] = {
        "orderId": d["orderId"],
        "name": d.get("name"),
        "contact": d.get("contact"),
        "address": d.get("address"),
        "lat": round(float(d.get("lat", 0)), 6),
        "lng": round(float(d.get("lng", 0)), 6),
        "date": d.get("date"),
        "slotStart": d.get("slotStart"),
        "status": d.get("status", "pending"),
        "risk": d.get("risk", "unknown"),
        "riskScore": d.get("riskScore"),
        "riskReason": list(d.get("riskReason") or []),
        "visibilityM": d.get("visibilityM"),
        "forecastSource": d.get("forecastSource"),
        "forecastFetchedAt": d.get("forecastFetchedAt"),
        "riskExecutionMode": d.get("riskExecutionMode"),
        "failedAttempts": int(d.get("failedAttempts", 0)),
        "customerConfirmed": bool(d.get("customerConfirmed", False)),
        "incompleteAddress": bool(d.get("incompleteAddress", False)),
        "agentId": d.get("agentId"),
        "rescheduledAt": d.get("rescheduledAt"),
        "hasActiveRescheduleToken": bool(d.get("rescheduleTokenHash")),
        "version": int(d.get("version", 1)),
        "isSample": bool(d.get("isSample", False)),
        "createdAt": d.get("createdAt"),
        "updatedAt": d.get("updatedAt"),
    }
    if with_secret:
        out["rescheduleTokenHash"] = d.get("rescheduleTokenHash")
        out["tokenExpiry"] = d.get("tokenExpiry")
    return out


def _sort_key(order: dict[str, Any]) -> tuple[str, str, str]:
    return (order.get("date") or "", order.get("slotStart") or "", order["orderId"])


class DynamoDBOrderRepository(OrderRepositoryInterface):
    """AWS DynamoDB adapter (enabled with STORAGE_BACKEND=dynamodb)."""

    mode_label = "dynamodb"
    is_aws = True

    def __init__(
        self,
        *,
        orders_table: str,
        slots_table: str,
        events_table: str,
        default_capacity: int = 8,
        region_name: str = "ap-south-1",
        timeout_seconds: float = 5.0,
        access: DynamoAccess | None = None,
    ) -> None:
        if not (orders_table and slots_table and events_table):
            raise RuntimeError("ORDERS_TABLE, SLOTS_TABLE and EVENTS_TABLE are required for DynamoDB storage")
        self.orders_table = orders_table
        self.slots_table = slots_table
        self.events_table = events_table
        self.capacity = default_capacity
        self.db = access or DynamoAccess(region_name, timeout_seconds)

    # ------------------------------------------------------------------ helpers
    def _raw(self, order_id: str) -> dict[str, Any] | None:
        res = self.db.table(self.orders_table).get_item(Key={"orderId": order_id}, ConsistentRead=True)
        return res.get("Item")

    @staticmethod
    def _event(
        order_id: str,
        event_type: str,
        actor: str,
        now_iso: str,
        *,
        reason: str | None = None,
        device_time: str | None = None,
        event_id: str | None = None,
    ) -> dict[str, Any]:
        return {
            "orderId": order_id,
            "eventId": event_id or str(uuid4()),
            "type": event_type,
            "actor": actor,
            "reason": reason,
            "deviceTime": device_time,
            "serverTime": now_iso,
        }

    def _put_event_item(self, event: dict[str, Any]) -> dict[str, Any]:
        return {
            "Put": {
                "TableName": self.events_table,
                "Item": self.db.ser(event),
                "ConditionExpression": "attribute_not_exists(eventId)",
            }
        }

    def _reserve_slot_item(self, day: str, slot_start: str) -> dict[str, Any]:
        return {
            "Update": {
                "TableName": self.slots_table,
                "Key": self.db.ser({"date": day, "slotStart": slot_start}),
                "UpdateExpression": "SET #cap = if_not_exists(#cap, :capacity) ADD #booked :one",
                "ConditionExpression": "attribute_not_exists(#booked) OR #booked < #cap",
                "ExpressionAttributeNames": {"#cap": "capacity", "#booked": "booked"},
                "ExpressionAttributeValues": self.db.ser({":capacity": self.capacity, ":one": 1}),
            }
        }

    def _release_slot_item(self, day: str, slot_start: str) -> dict[str, Any]:
        return {
            "Update": {
                "TableName": self.slots_table,
                "Key": self.db.ser({"date": day, "slotStart": slot_start}),
                "UpdateExpression": "ADD #booked :neg_one",
                "ConditionExpression": "attribute_exists(#booked) AND #booked >= :one",
                "ExpressionAttributeNames": {"#booked": "booked"},
                "ExpressionAttributeValues": self.db.ser({":neg_one": -1, ":one": 1}),
            }
        }

    def _update_item(
        self,
        order_id: str,
        changes: dict[str, Any],
        *,
        remove: tuple[str, ...] = (),
        condition: str,
        cond_names: dict[str, str],
        cond_values: dict[str, Any],
    ) -> dict[str, Any]:
        expression, names, values = build_update(changes, remove=remove)
        return {
            "Update": {
                "TableName": self.orders_table,
                "Key": self.db.ser({"orderId": order_id}),
                "UpdateExpression": expression,
                "ConditionExpression": condition,
                "ExpressionAttributeNames": {**names, **cond_names},
                "ExpressionAttributeValues": self.db.ser({**values, **cond_values}),
            }
        }

    @staticmethod
    def _risk_changes(risk_data: dict[str, Any], execution_mode: str) -> dict[str, Any]:
        return {
            "risk": risk_data["risk"],
            "riskScore": risk_data["riskScore"],
            "riskReason": list(risk_data.get("riskReason") or []),
            "visibilityM": risk_data.get("visibilityM"),
            "forecastSource": risk_data.get("forecastSource"),
            "forecastFetchedAt": risk_data.get("forecastFetchedAt"),
            "riskExecutionMode": execution_mode,
        }

    # --------------------------------------------------------------- operations
    def create(self, order: dict[str, Any], actor: str) -> dict[str, Any]:
        from botocore.exceptions import ClientError

        now = datetime.now(timezone.utc).isoformat()
        item: dict[str, Any] = {
            "orderId": order["orderId"],
            "name": order["name"],
            "contact": order["contact"],
            "address": order["address"],
            "lat": dec(round(float(order["lat"]), 6)),
            "lng": dec(round(float(order["lng"]), 6)),
            "date": order["date"],
            "slotStart": order["slotStart"],
            "status": order.get("status", "pending"),
            "risk": order.get("risk", "unknown"),
            "riskScore": order.get("riskScore"),
            "riskReason": list(order.get("riskReason") or []),
            "visibilityM": order.get("visibilityM"),
            "forecastSource": order.get("forecastSource"),
            "forecastFetchedAt": order.get("forecastFetchedAt"),
            "riskExecutionMode": order.get("riskExecutionMode"),
            "failedAttempts": int(order.get("failedAttempts", 0)),
            "customerConfirmed": bool(order.get("customerConfirmed", False)),
            "incompleteAddress": bool(order.get("incompleteAddress", False)),
            "version": int(order.get("version", 1)),
            "isSample": bool(order.get("isSample", False)),
            "createdAt": order.get("createdAt", now),
            "updatedAt": order.get("updatedAt", now),
        }
        event = self._event(order["orderId"], "created", actor, now)
        tx = [
            {
                "Put": {
                    "TableName": self.orders_table,
                    "Item": self.db.ser(item),
                    "ConditionExpression": "attribute_not_exists(orderId)",
                }
            },
            self._put_event_item(event),
            self._reserve_slot_item(order["date"], order["slotStart"]),
        ]
        try:
            self.db.transact(tx)
        except ClientError as exc:
            if error_code(exc) == CANCELLED:
                codes = cancellation_codes(exc)
                if len(codes) > 2 and codes[2] == "ConditionalCheckFailed":
                    raise SlotFull("Selected slot is full") from exc
            raise
        return order_from_item(item)

    def get(self, order_id: str) -> dict[str, Any] | None:
        item = self._raw(order_id)
        return order_from_item(item) if item else None

    def get_reschedule_record(self, order_id: str) -> dict[str, Any] | None:
        item = self._raw(order_id)
        return order_from_item(item, with_secret=True) if item else None

    def set_reschedule_token(
        self,
        order_id: str,
        token_hash: str,
        token_expiry: str,
        actor: str,
    ) -> dict[str, Any] | None:
        from botocore.exceptions import ClientError

        now = datetime.now(timezone.utc).isoformat()
        tx = [
            self._update_item(
                order_id,
                {"rescheduleTokenHash": token_hash, "tokenExpiry": token_expiry, "updatedAt": now},
                condition="attribute_exists(#oid)",
                cond_names={"#oid": "orderId"},
                cond_values={},
            ),
            self._put_event_item(
                self._event(order_id, "reschedule_link_issued", actor, now, reason=f"expires={token_expiry}"[:120])
            ),
        ]
        try:
            self.db.transact(tx)
        except ClientError as exc:
            if error_code(exc) == CANCELLED and cancellation_codes(exc)[:1] == ["ConditionalCheckFailed"]:
                return None
            raise
        return self.get(order_id)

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
        from botocore.exceptions import ClientError

        raw = self._raw(order_id)
        if not raw:
            raise OrderNotFound("Order not found")
        existing = order_from_item(raw, with_secret=True)
        if existing["status"] not in {"pending", "failed"}:
            raise InvalidRescheduleState("Only pending or failed orders can be updated")
        stored_hash = existing.get("rescheduleTokenHash")
        if not stored_hash or not hmac.compare_digest(stored_hash, token_hash_provided):
            raise InvalidRescheduleToken("Invalid or already used reschedule token")
        expiry = existing.get("tokenExpiry")
        if not expiry or datetime.fromisoformat(expiry) < datetime.fromisoformat(now_iso):
            raise ExpiredRescheduleToken("Reschedule link has expired")

        expected_version = existing["version"]
        old_date, old_slot = existing["date"], existing["slotStart"]
        reasons: list[str] = []

        candidate = {k: v for k, v in existing.items() if k not in {"rescheduleTokenHash", "tokenExpiry"}}
        candidate["status"] = "pending"
        slot_changes = False
        if action == "reschedule":
            assert new_date and new_slot_start
            slot_changes = (new_date, new_slot_start) != (old_date, old_slot)
            candidate["date"] = new_date
            candidate["slotStart"] = new_slot_start
            candidate["rescheduledAt"] = now_iso
            candidate["customerConfirmed"] = True
            event_type = "rescheduled"
            reasons.append(f"{old_date} {old_slot} -> {new_date} {new_slot_start}")
        elif action == "confirm":
            candidate["customerConfirmed"] = True
            event_type = "customer_confirmed"
            reasons.append(f"confirmed {old_date} {old_slot}")
        else:
            event_type = "address_corrected"

        if new_address is not None:
            candidate["address"] = new_address
            candidate["lat"] = round(float(new_lat), 6)
            candidate["lng"] = round(float(new_lng), 6)
            candidate["incompleteAddress"] = False
            reasons.append("address updated with verified coordinates")

        risk_data, execution = risk_evaluator(dict(candidate))
        execution_mode = execution.get("executedOn", "local")

        changes: dict[str, Any] = {
            "date": candidate["date"],
            "slotStart": candidate["slotStart"],
            "status": "pending",
            "address": candidate["address"],
            "lat": candidate["lat"],
            "lng": candidate["lng"],
            "incompleteAddress": candidate["incompleteAddress"],
            "customerConfirmed": candidate["customerConfirmed"],
            "rescheduledAt": candidate.get("rescheduledAt"),
            **self._risk_changes(risk_data, execution_mode),
            "version": expected_version + 1,
            "updatedAt": now_iso,
        }
        tx: list[dict[str, Any]] = [
            self._update_item(
                order_id,
                changes,
                remove=("rescheduleTokenHash", "tokenExpiry"),
                condition="#cv = :cv AND #cth = :cth",
                cond_names={"#cv": "version", "#cth": "rescheduleTokenHash"},
                cond_values={":cv": expected_version, ":cth": stored_hash},
            ),
            self._put_event_item(
                self._event(
                    order_id,
                    event_type,
                    f"customer:{order_id}",
                    now_iso,
                    reason="; ".join(reasons)[:120] if reasons else None,
                )
            ),
        ]
        slot_index = -1
        if action == "reschedule" and slot_changes:
            slot_index = len(tx)
            tx.append(self._reserve_slot_item(new_date, new_slot_start))
            tx.append(self._release_slot_item(old_date, old_slot))

        try:
            self.db.transact(tx)
        except ClientError as exc:
            if error_code(exc) == CANCELLED:
                codes = cancellation_codes(exc)
                if slot_index >= 0 and len(codes) > slot_index and codes[slot_index] == "ConditionalCheckFailed":
                    raise SlotFull("Selected slot is full") from exc
                if codes[:1] == ["ConditionalCheckFailed"]:
                    raise ConcurrencyConflict("Order was updated concurrently; please refresh") from exc
            raise

        return self.get(order_id) or candidate, execution

    def list_by_date(self, day: str) -> list[dict[str, Any]]:
        from boto3.dynamodb.conditions import Key

        items = self.db.query_all(
            self.orders_table,
            IndexName="DateSlotIndex",
            KeyConditionExpression=Key("date").eq(day),
        )
        orders = [order_from_item(i) for i in items]
        orders.sort(key=lambda o: (o["slotStart"] or "", o["orderId"]))
        return orders

    def list_pending(self, day: str | None = None) -> list[dict[str, Any]]:
        from boto3.dynamodb.conditions import Key

        condition = Key("status").eq("pending")
        if day:
            condition = condition & Key("date").eq(day)
        items = self.db.query_all(self.orders_table, IndexName="StatusDateIndex", KeyConditionExpression=condition)
        orders = [order_from_item(i) for i in items]
        orders.sort(key=_sort_key)
        return orders

    def assign_agent(self, order_id: str, agent_id: str, actor: str) -> dict[str, Any] | None:
        from botocore.exceptions import ClientError

        now = datetime.now(timezone.utc).isoformat()
        update = self._update_item(
            order_id,
            {"agentId": agent_id, "updatedAt": now},
            condition="attribute_exists(#oid)",
            cond_names={"#oid": "orderId"},
            cond_values={},
        )
        # Atomic version bump alongside the field updates.
        update["Update"]["UpdateExpression"] += " ADD #ver :one"
        update["Update"]["ExpressionAttributeNames"]["#ver"] = "version"
        update["Update"]["ExpressionAttributeValues"][":one"] = self.db.ser({"v": 1})["v"]
        tx = [update, self._put_event_item(self._event(order_id, "assigned", actor, now, reason=f"agent={agent_id}"))]
        try:
            self.db.transact(tx)
        except ClientError as exc:
            if error_code(exc) == CANCELLED and cancellation_codes(exc)[:1] == ["ConditionalCheckFailed"]:
                return None
            raise
        return self.get(order_id)

    def list_by_agent(self, agent_id: str, day: str | None = None) -> list[dict[str, Any]]:
        from boto3.dynamodb.conditions import Key

        condition = Key("agentId").eq(agent_id)
        if day:
            condition = condition & Key("date").eq(day)
        items = self.db.query_all(self.orders_table, IndexName="AgentDateIndex", KeyConditionExpression=condition)
        orders = [order_from_item(i) for i in items]
        orders.sort(key=_sort_key)
        return orders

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
        from botocore.exceptions import ClientError

        raw = self._raw(order_id)
        if not raw:
            return {"eventId": event_id, "orderId": order_id, "outcome": "rejected", "error": "Order not found"}, None
        row = order_from_item(raw, with_secret=True)

        if row.get("agentId") != agent_id:
            return (
                {
                    "eventId": event_id,
                    "orderId": order_id,
                    "outcome": "rejected",
                    "currentVersion": row["version"],
                    "error": "Order is not assigned to this agent",
                },
                None,
            )

        def public(order_row: dict[str, Any]) -> dict[str, Any]:
            return {k: v for k, v in order_row.items() if k not in {"rescheduleTokenHash", "tokenExpiry"}}

        existing_event = self.db.table(self.events_table).get_item(
            Key={"orderId": order_id, "eventId": event_id}, ConsistentRead=True
        )
        if existing_event.get("Item"):
            return (
                {
                    "eventId": event_id,
                    "orderId": order_id,
                    "outcome": "duplicate",
                    "currentVersion": row["version"],
                    "order": public(row),
                },
                None,
            )

        if row["version"] != expected_version:
            return (
                {
                    "eventId": event_id,
                    "orderId": order_id,
                    "outcome": "conflict",
                    "currentVersion": row["version"],
                    "error": f"Expected version {expected_version}, server version is {row['version']}",
                    "order": public(row),
                },
                None,
            )

        new_status = _VALID_AGENT_TRANSITIONS.get((row["status"], action))
        if not new_status:
            return (
                {
                    "eventId": event_id,
                    "orderId": order_id,
                    "outcome": "rejected",
                    "currentVersion": row["version"],
                    "error": f"Invalid transition: cannot apply '{action}' from status '{row['status']}'",
                },
                None,
            )

        new_failed_attempts = row["failedAttempts"]
        new_incomplete = row["incompleteAddress"]
        raw_token: str | None = None
        token_hash = row.get("rescheduleTokenHash")
        token_expiry = row.get("tokenExpiry")
        if new_status == "failed":
            new_failed_attempts += 1
            if reason == "incorrect_address":
                new_incomplete = True
            raw_token, token_hash, token_expiry = token_issuer()

        candidate = public(row)
        candidate["status"] = new_status
        candidate["failedAttempts"] = new_failed_attempts
        candidate["incompleteAddress"] = new_incomplete
        risk_data, execution = risk_evaluator(dict(candidate))
        execution_mode = execution.get("executedOn", "local")

        changes: dict[str, Any] = {
            "status": new_status,
            "failedAttempts": new_failed_attempts,
            "incompleteAddress": new_incomplete,
            "rescheduleTokenHash": token_hash,
            "tokenExpiry": token_expiry,
            **self._risk_changes(risk_data, execution_mode),
            "version": expected_version + 1,
            "updatedAt": now_iso,
        }
        tx = [
            self._update_item(
                order_id,
                changes,
                condition="#cv = :cv AND #cagent = :cagent",
                cond_names={"#cv": "version", "#cagent": "agentId"},
                cond_values={":cv": expected_version, ":cagent": agent_id},
            ),
            self._put_event_item(
                self._event(
                    order_id,
                    f"status_{new_status}",
                    f"agent:{agent_id}",
                    now_iso,
                    reason=reason,
                    device_time=device_time,
                    event_id=event_id,
                )
            ),
        ]
        try:
            self.db.transact(tx)
        except ClientError as exc:
            if error_code(exc) == CANCELLED:
                codes = cancellation_codes(exc)
                latest = self.get(order_id)
                if len(codes) > 1 and codes[1] == "ConditionalCheckFailed":
                    return (
                        {
                            "eventId": event_id,
                            "orderId": order_id,
                            "outcome": "duplicate",
                            "currentVersion": latest["version"] if latest else row["version"],
                            "order": latest,
                        },
                        None,
                    )
                if codes[:1] == ["ConditionalCheckFailed"]:
                    return (
                        {
                            "eventId": event_id,
                            "orderId": order_id,
                            "outcome": "conflict",
                            "currentVersion": latest["version"] if latest else row["version"],
                            "error": "Concurrent update conflict",
                        },
                        None,
                    )
            raise

        updated = self.get(order_id)
        result: dict[str, Any] = {
            "eventId": event_id,
            "orderId": order_id,
            "outcome": "applied",
            "currentVersion": updated["version"] if updated else expected_version + 1,
            "order": updated,
            "rescheduleOffered": new_status == "failed",
        }
        if new_status == "failed" and raw_token and token_expiry:
            result["rescheduleUrl"] = f"/reschedule/{order_id}?token={raw_token}"
            result["rescheduleExpiresAt"] = token_expiry
        return result, execution

    def update_risk(
        self,
        order_id: str,
        risk_data: dict[str, Any],
        execution_mode: str,
    ) -> dict[str, Any] | None:
        from botocore.exceptions import ClientError

        now = datetime.now(timezone.utc).isoformat()
        changes = {**self._risk_changes(risk_data, execution_mode), "updatedAt": now}
        expression, names, values = build_update(changes)
        names["#oid"] = "orderId"
        try:
            res = self.db.table(self.orders_table).update_item(
                Key={"orderId": order_id},
                UpdateExpression=expression,
                ConditionExpression="attribute_exists(#oid)",
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if error_code(exc) == CONDITION_FAILED:
                return None
            raise
        return order_from_item(res["Attributes"])

    def list_events(self, order_id: str) -> list[dict[str, Any]]:
        from boto3.dynamodb.conditions import Key

        items = self.db.query_all(
            self.events_table,
            KeyConditionExpression=Key("orderId").eq(order_id),
            ConsistentRead=True,
        )
        events = [
            {
                "orderId": d["orderId"],
                "eventId": d["eventId"],
                "type": d.get("type"),
                "actor": d.get("actor"),
                "reason": d.get("reason"),
                "deviceTime": d.get("deviceTime"),
                "serverTime": d.get("serverTime"),
            }
            for d in (from_dynamo(i) for i in items)
        ]
        events.sort(key=lambda e: e["serverTime"] or "")
        return events

    @staticmethod
    def _slot_from_item(item: dict[str, Any]) -> dict[str, Any]:
        d = from_dynamo(item)
        return {
            "date": d["date"],
            "slotStart": d["slotStart"],
            "capacity": int(d.get("capacity", 0)),
            "booked": int(d.get("booked", 0)),
        }

    def get_slot(self, day: str, slot_start: str) -> dict[str, Any] | None:
        res = self.db.table(self.slots_table).get_item(Key={"date": day, "slotStart": slot_start}, ConsistentRead=True)
        item = res.get("Item")
        return self._slot_from_item(item) if item else None

    def list_slots_for_dates(self, dates: list[str]) -> dict[tuple[str, str], dict[str, Any]]:
        from boto3.dynamodb.conditions import Key

        result: dict[tuple[str, str], dict[str, Any]] = {}
        for day in sorted(set(dates)):
            for item in self.db.query_all(
                self.slots_table, KeyConditionExpression=Key("date").eq(day), ConsistentRead=True
            ):
                slot = self._slot_from_item(item)
                result[(slot["date"], slot["slotStart"])] = slot
        return result
