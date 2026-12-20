"""AWS Lambda worker triggered by Amazon SQS to publish notifications to Amazon SNS.

Features:
- Partial batch failure reporting (`batchItemFailures`) for SQS retries & redrive to DLQ.
- Persistent DynamoDB deduplication (`attribute_not_exists(dedupeKey)` + TTL).
- Structured JSON CloudWatch logs without PII (no customer contact, address, or raw tokens).
- Disabled-by-default demo-only forced failure switch (`ALLOW_DEMO_FORCED_FAILURE=true`).
"""
from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

LOG = logging.getLogger(__name__)
LOG.setLevel(logging.INFO)


def _log_structured(level: int, event_name: str, **fields: Any) -> None:
    record = {"event": event_name, **fields}
    LOG.log(level, json.dumps(record, default=str))


def _dedupe_put(ddb_client: Any, table_name: str, dedupe_key: str, ttl_seconds: int = 86400) -> bool:
    """Persist deduplication marker. Returns True if new, False if already processed."""
    from botocore.exceptions import ClientError

    now = int(time.time())
    try:
        ddb_client.put_item(
            TableName=table_name,
            Item={
                "dedupeKey": {"S": dedupe_key},
                "processedAt": {"N": str(now)},
                "ttl": {"N": str(now + ttl_seconds)},
            },
            ConditionExpression="attribute_not_exists(dedupeKey)",
        )
        return True
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise


def process_sqs_batch(
    event: dict[str, Any],
    context: Any,
    *,
    sns_client: Any | None = None,
    ddb_client: Any | None = None,
) -> dict[str, Any]:
    """Process an SQS event batch and return partial batch failures for SQS retries."""
    import boto3

    topic_arn = os.environ["SNS_TOPIC_ARN"]
    dedupe_table = os.environ["NOTIFICATION_DEDUPE_TABLE"]
    allow_demo_fail = os.getenv("ALLOW_DEMO_FORCED_FAILURE", "false").strip().lower() == "true"
    global_force_fail = os.getenv("FORCE_NOTIFICATION_FAILURE", "false").strip().lower() == "true"

    sns = sns_client or boto3.client("sns")
    ddb = ddb_client or boto3.client("dynamodb")
    request_id = getattr(context, "aws_request_id", "local")

    failures: list[dict[str, str]] = []

    for record in event.get("Records", []):
        message_id = record.get("messageId", "unknown")
        receive_count = int((record.get("attributes") or {}).get("ApproximateReceiveCount", "1"))
        try:
            body = json.loads(record.get("body") or "{}")
            event_type = str(body.get("eventType") or "unknown")
            order_id = body.get("orderId")
            dedupe_key = str(body.get("dedupeKey") or message_id)
            payload = body.get("payload") or {}
            msg_force_fail = bool(body.get("forceFail", False))

            if allow_demo_fail and (global_force_fail or msg_force_fail):
                raise RuntimeError("Forced demo notification failure for SQS retry/DLQ verification")

            if not _dedupe_put(ddb, dedupe_table, dedupe_key):
                _log_structured(
                    logging.INFO,
                    "notification_duplicate_skipped",
                    requestId=request_id,
                    messageId=message_id,
                    dedupeKey=dedupe_key,
                    orderId=order_id,
                    eventType=event_type,
                    receiveCount=receive_count,
                )
                continue

            # Sanitized message: never include customer phone numbers, addresses, or raw tokens.
            subject = f"[LastMileIQ] {event_type} ({order_id or 'system'})"[:100]
            sns_body = json.dumps(
                {
                    "eventType": event_type,
                    "orderId": order_id,
                    "date": payload.get("date"),
                    "slotStart": payload.get("slotStart"),
                    "risk": payload.get("risk"),
                    "riskScore": payload.get("riskScore"),
                    "status": payload.get("status"),
                    "reason": payload.get("reason"),
                    "rescheduleOffered": payload.get("rescheduleOffered"),
                    "dedupeKey": dedupe_key,
                }
            )
            sns_resp = sns.publish(TopicArn=topic_arn, Subject=subject, Message=sns_body)
            _log_structured(
                logging.INFO,
                "notification_sns_published",
                requestId=request_id,
                messageId=message_id,
                snsMessageId=sns_resp.get("MessageId"),
                dedupeKey=dedupe_key,
                orderId=order_id,
                eventType=event_type,
                receiveCount=receive_count,
            )
        except Exception as exc:
            _log_structured(
                logging.ERROR,
                "notification_record_failed",
                requestId=request_id,
                messageId=message_id,
                receiveCount=receive_count,
                errorType=type(exc).__name__,
                errorMessage=str(exc),
            )
            failures.append({"itemIdentifier": message_id})

    return {"batchItemFailures": failures}


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """AWS Lambda entrypoint for SQS-triggered notification delivery."""
    return process_sqs_batch(event, context)
