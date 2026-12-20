"""DynamoDB notification outbox/DLQ and HTTP idempotency repositories.

Single `Notifications` table, PK `dedupeKey` (gives atomic idempotent enqueue), GSI `IdIndex` on `id`.
Rows carry `recordType` = "notification" | "dlq". Volumes are small (alerts), so summaries use Scan.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from repositories.dynamodb_common import (
    CONDITION_FAILED,
    DynamoAccess,
    build_update,
    error_code,
    from_dynamo,
    to_dynamo,
)
from repositories.interfaces import IdempotencyRepositoryInterface, NotificationRepositoryInterface


def _notif(item: dict[str, Any]) -> dict[str, Any]:
    d = from_dynamo(item)
    return {
        "id": d["id"],
        "eventType": d.get("eventType"),
        "orderId": d.get("orderId"),
        "dedupeKey": d["dedupeKey"],
        "payload": json.loads(d["payloadJson"]) if d.get("payloadJson") else {},
        "provider": d.get("provider", "aws"),
        "publishStatus": d.get("publishStatus", "outbox_pending"),
        "deliveryStatus": d.get("deliveryStatus", "pending"),
        "attempts": int(d.get("attempts", 0)),
        "maxAttempts": int(d.get("maxAttempts", 3)),
        "nextRetryAt": d.get("nextRetryAt"),
        "lastError": d.get("lastError"),
        "sqsMessageId": d.get("sqsMessageId"),
        "snsMessageId": d.get("snsMessageId"),
        "isSimulated": bool(d.get("isSimulated", False)),
        "forceFail": bool(d.get("forceFail", False)),
        "createdAt": d.get("createdAt"),
        "updatedAt": d.get("updatedAt"),
        "deliveredAt": d.get("deliveredAt"),
    }


def _dlq(item: dict[str, Any]) -> dict[str, Any]:
    d = from_dynamo(item)
    return {
        "id": d["id"],
        "notificationId": d.get("notificationId"),
        "eventType": d.get("eventType"),
        "orderId": d.get("orderId"),
        "dedupeKey": d.get("originalDedupeKey"),
        "attempts": int(d.get("attempts", 0)),
        "lastError": d.get("lastError"),
        "source": d.get("source", "dynamodb_dlq"),
        "isSimulated": False,
        "movedAt": d.get("movedAt"),
    }


class DynamoDBNotificationRepository(NotificationRepositoryInterface):
    def __init__(
        self,
        table_name: str,
        *,
        region_name: str = "ap-south-1",
        timeout_seconds: float = 5.0,
        access: DynamoAccess | None = None,
    ) -> None:
        if not table_name:
            raise RuntimeError("NOTIFICATIONS_TABLE is required for DynamoDB storage")
        self.table_name = table_name
        self.db = access or DynamoAccess(region_name, timeout_seconds)

    @property
    def _table(self) -> Any:
        return self.db.table(self.table_name)

    def _by_id(self, notification_id: str) -> dict[str, Any] | None:
        from boto3.dynamodb.conditions import Key

        items = self.db.query_all(
            self.table_name, IndexName="IdIndex", KeyConditionExpression=Key("id").eq(notification_id)
        )
        for item in items:
            if item.get("recordType", "notification") == "notification":
                return item
        return None

    def _update(
        self,
        item: dict[str, Any],
        changes: dict[str, Any],
        remove: tuple[str, ...] = (),
        condition: tuple[str, dict[str, str], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        expression, names, values = build_update(changes, remove=remove)
        kwargs: dict[str, Any] = {
            "Key": {"dedupeKey": item["dedupeKey"]},
            "UpdateExpression": expression,
            "ExpressionAttributeNames": names,
            "ReturnValues": "ALL_NEW",
        }
        if condition:
            cond_expr, cond_names, cond_values = condition
            kwargs["ConditionExpression"] = cond_expr
            kwargs["ExpressionAttributeNames"] = {**names, **cond_names}
            values = {**values, **to_dynamo(cond_values)}
        if values:
            kwargs["ExpressionAttributeValues"] = values
        return self._table.update_item(**kwargs)["Attributes"]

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
        from botocore.exceptions import ClientError

        now = datetime.now(timezone.utc).isoformat()
        item = to_dynamo(
            {
                "dedupeKey": dedupe_key,
                "id": str(uuid4()),
                "recordType": "notification",
                "eventType": event_type,
                "orderId": order_id,
                "payloadJson": json.dumps(payload),
                "provider": provider,
                "publishStatus": "outbox_pending",
                "deliveryStatus": "pending",
                "attempts": 0,
                "maxAttempts": max_attempts,
                "nextRetryAt": now,
                "isSimulated": is_simulated,
                "forceFail": force_fail,
                "createdAt": now,
                "updatedAt": now,
            }
        )
        try:
            self._table.put_item(Item=item, ConditionExpression="attribute_not_exists(dedupeKey)")
        except ClientError as exc:
            if error_code(exc) == CONDITION_FAILED:
                existing = self._table.get_item(Key={"dedupeKey": dedupe_key}, ConsistentRead=True).get("Item")
                if existing:
                    return _notif(existing), False
            raise
        return _notif(item), True

    def mark_published(
        self,
        notification_id: str,
        *,
        provider: str,
        is_simulated: bool,
        sqs_message_id: str | None = None,
    ) -> dict[str, Any] | None:
        item = self._by_id(notification_id)
        if not item:
            return None
        changes: dict[str, Any] = {
            "provider": provider,
            "isSimulated": is_simulated,
            "publishStatus": "enqueued",
            "lastError": None,
            "updatedAt": datetime.now(timezone.utc).isoformat(),
        }
        if sqs_message_id:
            changes["sqsMessageId"] = sqs_message_id
            changes["deliveryStatus"] = "enqueued_sqs"
        return _notif(self._update(item, changes))

    def mark_publish_failed(self, notification_id: str, error: str) -> dict[str, Any] | None:
        item = self._by_id(notification_id)
        if not item:
            return None
        return _notif(
            self._update(
                item,
                {
                    "publishStatus": "publish_failed",
                    "lastError": error[:500],
                    "updatedAt": datetime.now(timezone.utc).isoformat(),
                },
            )
        )

    def list_outbox_recoverable(self, limit: int = 50) -> list[dict[str, Any]]:
        from boto3.dynamodb.conditions import Attr

        raw = self.db.scan_all(
            self.table_name,
            FilterExpression=Attr("recordType").eq("notification")
            & Attr("publishStatus").is_in(["outbox_pending", "publish_failed"]),
        )
        items = sorted((_notif(i) for i in raw), key=lambda n: n["createdAt"] or "")
        return items[:limit]

    def claim_due_local_notifications(self, now_iso: str, limit: int = 25) -> list[dict[str, Any]]:
        from boto3.dynamodb.conditions import Attr
        from botocore.exceptions import ClientError

        raw = self.db.scan_all(
            self.table_name,
            FilterExpression=Attr("recordType").eq("notification")
            & Attr("provider").eq("local")
            & Attr("publishStatus").eq("enqueued")
            & Attr("deliveryStatus").is_in(["pending", "retrying"]),
        )
        due = [i for i in raw if not i.get("nextRetryAt") or i["nextRetryAt"] <= now_iso]
        due.sort(key=lambda i: i.get("createdAt", ""))
        claimed: list[dict[str, Any]] = []
        for item in due[:limit]:
            try:
                updated = self._update(
                    item,
                    {"deliveryStatus": "processing", "updatedAt": now_iso},
                    condition=("#ds IN (:p, :r)", {"#ds": "deliveryStatus"}, {":p": "pending", ":r": "retrying"}),
                )
            except ClientError as exc:
                if error_code(exc) == CONDITION_FAILED:
                    continue
                raise
            claimed.append(_notif(updated))
        return claimed

    def mark_local_succeeded(self, notification_id: str, delivered_at: str) -> dict[str, Any] | None:
        item = self._by_id(notification_id)
        if not item:
            return None
        updated = self._update(
            item,
            {
                "deliveryStatus": "successful",
                "lastError": None,
                "nextRetryAt": None,
                "deliveredAt": delivered_at,
                "updatedAt": delivered_at,
            },
        )
        self._table.update_item(
            Key={"dedupeKey": item["dedupeKey"]},
            UpdateExpression="ADD attempts :one",
            ExpressionAttributeValues={":one": 1},
        )
        return _notif(self._table.get_item(Key={"dedupeKey": updated["dedupeKey"]}, ConsistentRead=True)["Item"])

    def record_local_failure(
        self,
        notification_id: str,
        *,
        error: str,
        retry_delay_seconds: int,
        now_dt: Any,
    ) -> dict[str, Any] | None:
        item = self._by_id(notification_id)
        if not item:
            return None
        now_iso = now_dt.isoformat()
        attempts = int(item.get("attempts", 0)) + 1
        max_attempts = int(item.get("maxAttempts", 3))
        changes: dict[str, Any] = {"attempts": attempts, "lastError": error[:500], "updatedAt": now_iso}
        if attempts >= max_attempts:
            changes.update({"deliveryStatus": "failed", "nextRetryAt": None})
            dlq_key = f"dlq#{item['id']}"
            try:
                self._table.put_item(
                    Item=to_dynamo(
                        {
                            "dedupeKey": dlq_key,
                            "id": str(uuid4()),
                            "recordType": "dlq",
                            "notificationId": item["id"],
                            "eventType": item.get("eventType"),
                            "orderId": item.get("orderId"),
                            "originalDedupeKey": item["dedupeKey"],
                            "attempts": attempts,
                            "lastError": error[:500],
                            "source": "dynamodb_dlq",
                            "movedAt": now_iso,
                        }
                    ),
                    ConditionExpression="attribute_not_exists(dedupeKey)",
                )
            except Exception as exc:  # noqa: BLE001 - already-in-DLQ is fine, anything else re-raised
                if error_code(exc) != CONDITION_FAILED:
                    raise
        else:
            changes.update(
                {
                    "deliveryStatus": "retrying",
                    "nextRetryAt": (now_dt + timedelta(seconds=retry_delay_seconds)).isoformat(),
                }
            )
        return _notif(self._update(item, changes))

    def replay_dlq(self, dlq_id: str, now_iso: str) -> dict[str, Any] | None:
        from boto3.dynamodb.conditions import Key

        hits = self.db.query_all(self.table_name, IndexName="IdIndex", KeyConditionExpression=Key("id").eq(dlq_id))
        dlq_row = next((h for h in hits if h.get("recordType") == "dlq"), None)
        if not dlq_row:
            return None
        notif = self._by_id(dlq_row["notificationId"])
        if not notif:
            return None
        updated = self._update(
            notif,
            {
                "deliveryStatus": "pending",
                "attempts": 0,
                "lastError": None,
                "forceFail": False,
                "nextRetryAt": now_iso,
                "updatedAt": now_iso,
            },
        )
        self._table.delete_item(Key={"dedupeKey": dlq_row["dedupeKey"]})
        return _notif(updated)

    def get_summary(self, limit: int = 50) -> dict[str, Any]:
        raw = self.db.scan_all(self.table_name)
        notifs = [_notif(i) for i in raw if i.get("recordType", "notification") == "notification"]
        dlqs = [_dlq(i) for i in raw if i.get("recordType") == "dlq"]
        notifs.sort(key=lambda n: n["createdAt"] or "", reverse=True)
        dlqs.sort(key=lambda n: n["movedAt"] or "", reverse=True)
        counts: dict[str, int] = {}
        for n in notifs:
            counts[n["deliveryStatus"]] = counts.get(n["deliveryStatus"], 0) + 1
        outbox = sum(1 for n in notifs if n["publishStatus"] in {"outbox_pending", "publish_failed"})
        return {
            "items": notifs[:limit],
            "dlqItems": dlqs[:limit],
            "counts": {
                "pending": counts.get("pending", 0),
                "processing": counts.get("processing", 0),
                "retrying": counts.get("retrying", 0),
                "successful": counts.get("successful", 0),
                "failed": counts.get("failed", 0),
                "enqueuedSqs": counts.get("enqueued_sqs", 0),
                "outboxRecoverable": outbox,
                "dlq": len(dlqs),
            },
        }


class DynamoDBIdempotencyRepository(IdempotencyRepositoryInterface):
    """Idempotency records keyed by `ownerRoute` + `idempotencyKey` with a 24 h TTL."""

    TTL_SECONDS = 86400

    def __init__(
        self,
        table_name: str,
        *,
        region_name: str = "ap-south-1",
        timeout_seconds: float = 5.0,
        access: DynamoAccess | None = None,
    ) -> None:
        if not table_name:
            raise RuntimeError("IDEMPOTENCY_TABLE is required for DynamoDB storage")
        self.table_name = table_name
        self.db = access or DynamoAccess(region_name, timeout_seconds)

    @staticmethod
    def _pk(owner_id: str, route_key: str) -> str:
        return f"{owner_id}|{route_key}"

    def lookup(self, owner_id: str, route_key: str, idempotency_key: str) -> dict[str, Any] | None:
        item = self.db.table(self.table_name).get_item(
            Key={"ownerRoute": self._pk(owner_id, route_key), "idempotencyKey": idempotency_key},
            ConsistentRead=True,
        ).get("Item")
        if not item:
            return None
        d = from_dynamo(item)
        return {
            "requestHash": d["requestHash"],
            "statusCode": int(d["statusCode"]),
            "responsePayload": json.loads(d["responseJson"]),
            "createdAt": d["createdAt"],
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
        from botocore.exceptions import ClientError

        now = datetime.now(timezone.utc)
        try:
            self.db.table(self.table_name).put_item(
                Item=to_dynamo(
                    {
                        "ownerRoute": self._pk(owner_id, route_key),
                        "idempotencyKey": idempotency_key,
                        "requestHash": request_hash,
                        "statusCode": status_code,
                        "responseJson": json.dumps(response_payload, default=str),
                        "createdAt": now.isoformat(),
                        "ttl": int(now.timestamp()) + self.TTL_SECONDS,
                    }
                ),
                ConditionExpression="attribute_not_exists(ownerRoute)",
            )
        except ClientError as exc:
            if error_code(exc) != CONDITION_FAILED:
                raise
