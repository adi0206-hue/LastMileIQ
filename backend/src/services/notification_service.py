"""Reliable notification services: LocalNotificationService (SQLite queue/DLQ) and AwsNotificationService (SQS/SNS).

Both implementations use the SQLite `notifications` table as a durable outbox so database
state mutations never silently lose notifications when publishing fails.
Boto3 clients are never imported or initialized in local mode.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Callable
from uuid import uuid4

from repositories.interfaces import NotificationRepositoryInterface
from services.interfaces import NotificationServiceInterface

LOG = logging.getLogger(__name__)


def sanitize_notification_payload(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Strip PII (contact, address, raw tokens) from notification payloads."""
    sanitized: dict[str, Any] = {
        "eventType": event_type,
        "orderId": payload.get("orderId"),
        "date": payload.get("date"),
        "slotStart": payload.get("slotStart"),
        "risk": payload.get("risk"),
        "riskScore": payload.get("riskScore"),
        "status": payload.get("status"),
        "reason": payload.get("reason"),
        "rescheduleOffered": bool(payload.get("rescheduleOffered", False)),
        "rescheduleExpiresAt": payload.get("rescheduleExpiresAt"),
        "isTest": bool(payload.get("isTest", False)),
    }
    return {k: v for k, v in sanitized.items() if v is not None}


class LocalNotificationService(NotificationServiceInterface):
    """Persistent SQLite notification queue + retry worker + local DLQ (explicitly simulated)."""

    mode_label = "local_simulated_queue"
    is_aws = False
    is_simulated = True

    def __init__(
        self,
        repo: NotificationRepositoryInterface,
        *,
        max_attempts: int = 3,
        retry_delay_seconds: int = 10,
        allow_demo_forced_failure: bool = False,
        force_failure_env: bool = False,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.repo = repo
        self.max_attempts = max_attempts
        self.retry_delay_seconds = retry_delay_seconds
        self.allow_demo_forced_failure = allow_demo_forced_failure
        self.force_failure_env = force_failure_env
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))

    def _effective_force_fail(self, requested_force_fail: bool) -> bool:
        if not self.allow_demo_forced_failure:
            return False
        return bool(requested_force_fail or self.force_failure_env)

    def notify(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        dedupe_key: str | None = None,
        force_fail: bool = False,
    ) -> dict[str, Any]:
        clean_payload = sanitize_notification_payload(event_type, payload)
        key = dedupe_key or f"{event_type}:{clean_payload.get('orderId') or 'global'}:{uuid4()}"
        effective_force_fail = self._effective_force_fail(force_fail)

        record, created = self.repo.enqueue_outbox(
            event_type=event_type,
            order_id=clean_payload.get("orderId"),
            dedupe_key=key,
            payload=clean_payload,
            provider="local",
            is_simulated=True,
            max_attempts=self.max_attempts,
            force_fail=effective_force_fail,
        )
        if not created:
            return record

        published = self.repo.mark_published(record["id"], provider="local", is_simulated=True)
        LOG.info(
            "local_notification_enqueued id=%s event_type=%s order_id=%s simulated=true",
            record["id"],
            event_type,
            clean_payload.get("orderId"),
        )
        return published or record

    def recover_outbox(self, limit: int = 50) -> dict[str, int]:
        recoverable = self.repo.list_outbox_recoverable(limit=limit)
        recovered = 0
        for item in recoverable:
            self.repo.mark_published(item["id"], provider="local", is_simulated=True)
            recovered += 1
        return {"checked": len(recoverable), "recovered": recovered, "failed": 0}

    def process_pending(self, limit: int = 25) -> dict[str, Any]:
        """Process due pending/retrying local notifications with up to max_attempts and DLQ."""
        recovery = self.recover_outbox(limit=limit)
        now_dt = self._now_fn()
        claimed = self.repo.claim_due_local_notifications(now_dt.isoformat(), limit=limit)

        succeeded = 0
        retrying = 0
        moved_to_dlq = 0

        for item in claimed:
            should_fail = self._effective_force_fail(bool(item.get("forceFail")))
            if should_fail:
                updated = self.repo.record_local_failure(
                    item["id"],
                    error="Forced demo notification failure (ALLOW_DEMO_FORCED_FAILURE=true)",
                    retry_delay_seconds=self.retry_delay_seconds,
                    now_dt=now_dt,
                )
                if updated and updated["deliveryStatus"] == "failed":
                    moved_to_dlq += 1
                else:
                    retrying += 1
            else:
                self.repo.mark_local_succeeded(item["id"], delivered_at=now_dt.isoformat())
                succeeded += 1

        return {
            "provider": "local",
            "isAws": False,
            "isSimulated": True,
            "outbox": recovery,
            "claimed": len(claimed),
            "succeeded": succeeded,
            "retrying": retrying,
            "movedToDlq": moved_to_dlq,
        }

    def replay_dlq(self, dlq_id: str) -> dict[str, Any] | None:
        return self.repo.replay_dlq(dlq_id, now_iso=self._now_fn().isoformat())

    def get_reliability_status(self, limit: int = 50) -> dict[str, Any]:
        summary = self.repo.get_summary(limit=limit)
        return {
            "provider": "local",
            "backend": self.mode_label,
            "isAws": False,
            "isSimulated": True,
            "label": "Simulated local SQLite queue and DLQ (not real AWS SQS/SNS/CloudWatch)",
            "allowDemoForcedFailure": self.allow_demo_forced_failure,
            "counts": summary["counts"],
            "items": summary["items"],
            "dlqItems": summary["dlqItems"],
            "awsMetrics": None,
            "awsMetricsNote": "CloudWatch/SQS metrics are disabled in local mode.",
        }


class AwsNotificationService(NotificationServiceInterface):
    """Publishes durable outbox notifications to Amazon SQS -> Lambda -> SNS."""

    mode_label = "aws_sqs_sns"
    is_aws = True
    is_simulated = False

    def __init__(
        self,
        repo: NotificationRepositoryInterface,
        *,
        queue_url: str,
        dlq_url: str = "",
        dlq_alarm_name: str = "",
        region_name: str = "ap-south-1",
        timeout_seconds: float = 5.0,
        max_attempts: int = 3,
        enable_cloudwatch: bool = False,
        allow_demo_forced_failure: bool = False,
        force_failure_env: bool = False,
        sqs_client: Any | None = None,
        cloudwatch_client: Any | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.repo = repo
        self.queue_url = queue_url
        self.dlq_url = dlq_url
        self.dlq_alarm_name = dlq_alarm_name
        self.region_name = region_name
        self.timeout_seconds = timeout_seconds
        self.max_attempts = max_attempts
        self.enable_cloudwatch = enable_cloudwatch
        self.allow_demo_forced_failure = allow_demo_forced_failure
        self.force_failure_env = force_failure_env
        self._sqs = sqs_client
        self._cloudwatch = cloudwatch_client
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))

    def _get_sqs(self) -> Any:
        if self._sqs is None:
            import boto3
            from botocore.config import Config

            cfg = Config(
                region_name=self.region_name,
                connect_timeout=self.timeout_seconds,
                read_timeout=self.timeout_seconds,
                retries={"max_attempts": 2},
            )
            self._sqs = boto3.client("sqs", region_name=self.region_name, config=cfg)
        return self._sqs

    def _get_cloudwatch(self) -> Any:
        if self._cloudwatch is None:
            import boto3
            from botocore.config import Config

            cfg = Config(
                region_name=self.region_name,
                connect_timeout=self.timeout_seconds,
                read_timeout=self.timeout_seconds,
                retries={"max_attempts": 1},
            )
            self._cloudwatch = boto3.client("cloudwatch", region_name=self.region_name, config=cfg)
        return self._cloudwatch

    def _effective_force_fail(self, requested_force_fail: bool) -> bool:
        if not self.allow_demo_forced_failure:
            return False
        return bool(requested_force_fail or self.force_failure_env)

    def _publish_to_sqs(self, record: dict[str, Any]) -> dict[str, Any]:
        if not self.queue_url:
            raise RuntimeError("NOTIFICATION_QUEUE_URL is not configured")

        message_body = {
            "notificationId": record["id"],
            "eventType": record["eventType"],
            "orderId": record.get("orderId"),
            "dedupeKey": record["dedupeKey"],
            "payload": record["payload"],
            "forceFail": bool(record.get("forceFail")),
            "enqueuedAt": self._now_fn().isoformat(),
        }
        response = self._get_sqs().send_message(
            QueueUrl=self.queue_url,
            MessageBody=json.dumps(message_body),
            MessageAttributes={
                "eventType": {"DataType": "String", "StringValue": record["eventType"]},
                "dedupeKey": {"DataType": "String", "StringValue": record["dedupeKey"]},
            },
        )
        msg_id = response.get("MessageId")
        updated = self.repo.mark_published(
            record["id"],
            provider="aws",
            is_simulated=False,
            sqs_message_id=msg_id,
        )
        return updated or record

    def notify(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        dedupe_key: str | None = None,
        force_fail: bool = False,
    ) -> dict[str, Any]:
        clean_payload = sanitize_notification_payload(event_type, payload)
        key = dedupe_key or f"{event_type}:{clean_payload.get('orderId') or 'global'}:{uuid4()}"
        effective_force_fail = self._effective_force_fail(force_fail)

        record, created = self.repo.enqueue_outbox(
            event_type=event_type,
            order_id=clean_payload.get("orderId"),
            dedupe_key=key,
            payload=clean_payload,
            provider="aws",
            is_simulated=False,
            max_attempts=self.max_attempts,
            force_fail=effective_force_fail,
        )
        if not created and record.get("publishStatus") == "enqueued":
            return record

        try:
            return self._publish_to_sqs(record)
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            LOG.warning("aws_sqs_publish_failed_stored_in_outbox id=%s err=%s", record["id"], err)
            failed = self.repo.mark_publish_failed(record["id"], err)
            return failed or record

    def recover_outbox(self, limit: int = 50) -> dict[str, int]:
        recoverable = self.repo.list_outbox_recoverable(limit=limit)
        recovered = 0
        failed = 0
        for item in recoverable:
            try:
                self._publish_to_sqs(item)
                recovered += 1
            except Exception as exc:
                self.repo.mark_publish_failed(item["id"], f"{type(exc).__name__}: {exc}")
                failed += 1
        return {"checked": len(recoverable), "recovered": recovered, "failed": failed}

    def process_pending(self, limit: int = 25) -> dict[str, Any]:
        """Recover any outbox publish failures; actual delivery is executed by AWS Lambda SQS trigger."""
        recovery = self.recover_outbox(limit=limit)
        return {
            "provider": "aws",
            "isAws": True,
            "isSimulated": False,
            "outbox": recovery,
            "note": "SQS messages are consumed asynchronously by the deployed AWS Lambda worker.",
        }

    def replay_dlq(self, dlq_id: str) -> dict[str, Any] | None:
        return self.repo.replay_dlq(dlq_id, now_iso=self._now_fn().isoformat())

    def _fetch_real_aws_metrics(self) -> tuple[dict[str, Any] | None, str | None]:
        if not self.enable_cloudwatch:
            return None, "ENABLE_AWS_CLOUDWATCH=false (only local outbox state is shown)."
        metrics: dict[str, Any] = {"source": "aws_sqs_cloudwatch", "region": self.region_name}
        try:
            sqs = self._get_sqs()
            if self.queue_url:
                q_attrs = sqs.get_queue_attributes(
                    QueueUrl=self.queue_url,
                    AttributeNames=[
                        "ApproximateNumberOfMessages",
                        "ApproximateNumberOfMessagesNotVisible",
                    ],
                ).get("Attributes", {})
                metrics["queueVisible"] = int(q_attrs.get("ApproximateNumberOfMessages", 0))
                metrics["queueInFlight"] = int(q_attrs.get("ApproximateNumberOfMessagesNotVisible", 0))
            if self.dlq_url:
                dlq_attrs = sqs.get_queue_attributes(
                    QueueUrl=self.dlq_url,
                    AttributeNames=["ApproximateNumberOfMessages"],
                ).get("Attributes", {})
                metrics["dlqVisible"] = int(dlq_attrs.get("ApproximateNumberOfMessages", 0))
            if self.dlq_alarm_name:
                alarms = self._get_cloudwatch().describe_alarms(
                    AlarmNames=[self.dlq_alarm_name]
                ).get("MetricAlarms", [])
                if alarms:
                    metrics["dlqAlarmState"] = alarms[0].get("StateValue")
                    metrics["dlqAlarmReason"] = alarms[0].get("StateReason")
            return metrics, None
        except Exception as exc:
            return None, f"Failed to fetch live AWS SQS/CloudWatch metrics: {type(exc).__name__}: {exc}"

    def get_reliability_status(self, limit: int = 50) -> dict[str, Any]:
        summary = self.repo.get_summary(limit=limit)
        aws_metrics, note = self._fetch_real_aws_metrics()
        return {
            "provider": "aws",
            "backend": self.mode_label,
            "isAws": True,
            "isSimulated": False,
            "label": "AWS SQS -> Lambda -> SNS integration (local table tracks outbox handoff)",
            "allowDemoForcedFailure": self.allow_demo_forced_failure,
            "counts": summary["counts"],
            "items": summary["items"],
            "dlqItems": summary["dlqItems"],
            "awsMetrics": aws_metrics,
            "awsMetricsNote": note,
        }
