"""Tests for Phase 5 reliable notifications, durable outbox, DLQ, idempotency, and Moto AWS adapters."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import boto3
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "backend" / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from app import create_app
from config import Settings
from db import create_engine_and_session, init_db
from notification_lambda import lambda_handler as notification_lambda_handler
from repositories import SQLiteNotificationRepository
from services.notification_service import AwsNotificationService


def _make_client(tmp_path: Path, name: str = "phase5.db", **overrides) -> TestClient:
    db_path = (tmp_path / name).as_posix()
    settings = Settings(
        app_mode="local",
        database_url=f"sqlite:///{db_path}",
        default_slot_capacity=8,
        auth_mode="local",
        auth_secret="test-only-hmac-secret",
        seed_demo_users=True,
        demo_owner_password="OwnerTestPassword!1",
        demo_agent_password="AgentTestPassword!1",
        enable_weather_scheduler=False,
        enable_notification_worker=False,
        notification_retry_delay_seconds=0,
        **overrides,
    )
    return TestClient(create_app(settings))


def _login_headers(client: TestClient, username: str, password: str) -> dict[str, str]:
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['token']}"}


def test_local_notification_queue_retries_3_times_moves_to_dlq_and_replays(tmp_path: Path) -> None:
    with _make_client(tmp_path, name="local_dlq.db", allow_demo_forced_failure=True) as client:
        owner_hdr = _login_headers(client, "owner-demo", "OwnerTestPassword!1")
        agent_hdr = _login_headers(client, "agent-demo", "AgentTestPassword!1")

        # Agent forbidden from notification reliability endpoints
        assert client.get("/api/notifications", headers=agent_hdr).status_code == 403
        assert client.post("/api/notifications/process", headers=agent_hdr).status_code == 403

        # Enqueue a forced-failure notification
        enq = client.post(
            "/api/notifications/test",
            json={"orderId": "ord-demo-1", "eventType": "high_risk_detected", "forceFail": True},
            headers=owner_hdr,
        )
        assert enq.status_code == 200
        assert enq.json()["isSimulated"] is True
        assert enq.json()["isAws"] is False

        # Attempt 1 -> retrying, Attempt 2 -> retrying, Attempt 3 -> failed + moved to local DLQ
        p1 = client.post("/api/notifications/process", headers=owner_hdr).json()
        assert p1["retrying"] == 1 and p1["movedToDlq"] == 0

        p2 = client.post("/api/notifications/process", headers=owner_hdr).json()
        assert p2["retrying"] == 1 and p2["movedToDlq"] == 0

        p3 = client.post("/api/notifications/process", headers=owner_hdr).json()
        assert p3["movedToDlq"] == 1

        status = client.get("/api/notifications", headers=owner_hdr).json()
        assert status["provider"] == "local"
        assert status["isSimulated"] is True
        assert status["isAws"] is False
        assert status["awsMetrics"] is None
        assert status["counts"]["failed"] == 1
        assert status["counts"]["dlq"] == 1
        dlq_id = status["dlqItems"][0]["id"]

        # Replay from local DLQ succeeds (replay clears forceFail)
        replay = client.post(f"/api/notifications/dlq/{dlq_id}/replay", headers=owner_hdr)
        assert replay.status_code == 200
        p4 = client.post("/api/notifications/process", headers=owner_hdr).json()
        assert p4["succeeded"] == 1

        final_status = client.get("/api/notifications", headers=owner_hdr).json()
        assert final_status["counts"]["successful"] == 1
        assert final_status["counts"]["dlq"] == 0


def test_forced_failure_disabled_by_default_and_local_mode_skips_boto3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "boto3", None)
    with _make_client(tmp_path, name="no_boto_notif.db", allow_demo_forced_failure=False) as client:
        owner_hdr = _login_headers(client, "owner-demo", "OwnerTestPassword!1")

        rejected = client.post(
            "/api/notifications/test",
            json={"orderId": "ord-1", "forceFail": True},
            headers=owner_hdr,
        )
        assert rejected.status_code == 400

        # High-risk simulation and reschedule link generation create durable notifications
        client.post(
            "/api/orders",
            json={
                "name": "High Risk Customer",
                "contact": "9876543210",
                "address": "Tajganj, Agra",
                "lat": 27.18,
                "lng": 78.01,
                "date": "2026-12-20",
                "slotStart": "09:00",
                "sample": True,
            },
            headers=owner_hdr,
        )
        sim = client.post(
            "/api/simulate",
            json={"locationCell": "27.18,78.01", "date": "2026-12-20", "slotStart": "09:00", "visibilityM": 100},
            headers=owner_hdr,
        )
        oid = sim.json()["items"][0]["orderId"]
        client.post(f"/api/orders/{oid}/reschedule-link", headers=owner_hdr)

        proc = client.post("/api/notifications/process", headers=owner_hdr).json()
        assert proc["succeeded"] >= 2
        status = client.get("/api/notifications", headers=owner_hdr).json()
        event_types = {item["eventType"] for item in status["items"]}
        assert {"high_risk_detected", "reschedule_opportunity"}.issubset(event_types)


def test_http_idempotency_for_create_and_csv_import(tmp_path: Path) -> None:
    with _make_client(tmp_path, name="idempotency.db") as client:
        owner_hdr = _login_headers(client, "owner-demo", "OwnerTestPassword!1")
        order_payload = {
            "name": "Idempotent Order",
            "contact": "9876543210",
            "address": "10 MG Road, Agra",
            "lat": 27.18,
            "lng": 78.01,
            "date": "2026-12-20",
            "slotStart": "09:00",
            "sample": True,
        }

        first = client.post(
            "/api/orders",
            json=order_payload,
            headers={**owner_hdr, "Idempotency-Key": "create-key-1"},
        )
        assert first.status_code == 201
        assert "x-idempotent-replay" not in first.headers

        # Same key + same payload replays exact order without double-booking slot
        replay = client.post(
            "/api/orders",
            json=order_payload,
            headers={**owner_hdr, "Idempotency-Key": "create-key-1"},
        )
        assert replay.status_code == 201
        assert replay.headers.get("x-idempotent-replay") == "true"
        assert replay.json()["orderId"] == first.json()["orderId"]
        assert client.app.state.registry.orders_repo.get_slot("2026-12-20", "09:00")["booked"] == 1

        # Same key + different payload => 409 Conflict
        mismatch = client.post(
            "/api/orders",
            json={**order_payload, "name": "Different Customer"},
            headers={**owner_hdr, "Idempotency-Key": "create-key-1"},
        )
        assert mismatch.status_code == 409

        # CSV import idempotency
        csv_text = (
            "name,contact,address,lat,lng,date,slotStart\n"
            "CSV One,9876543211,Agra 1,27.18,78.01,2026-12-21,12:00\n"
            "CSV Two,9876543212,Agra 2,27.18,78.01,2026-12-21,12:00"
        )
        imp1 = client.post(
            "/api/orders/import",
            json={"csv": csv_text, "sample": True},
            headers={**owner_hdr, "Idempotency-Key": "import-key-1"},
        )
        assert imp1.status_code == 200
        assert imp1.json()["created"] == 2

        imp2 = client.post(
            "/api/orders/import",
            json={"csv": csv_text, "sample": True},
            headers={**owner_hdr, "Idempotency-Key": "import-key-1"},
        )
        assert imp2.status_code == 200
        assert imp2.headers.get("x-idempotent-replay") == "true"
        assert imp2.json()["orderIds"] == imp1.json()["orderIds"]
        assert client.app.state.registry.orders_repo.get_slot("2026-12-21", "12:00")["booked"] == 2


def test_durable_outbox_recovers_when_aws_publish_initially_fails(tmp_path: Path) -> None:
    db_path = (tmp_path / "outbox.db").as_posix()
    engine, session_factory = create_engine_and_session(f"sqlite:///{db_path}")
    init_db(engine)
    repo = SQLiteNotificationRepository(session_factory)

    class FlakySqsClient:
        def __init__(self) -> None:
            self.fail = True
            self.sent: list[dict] = []

        def send_message(self, **kwargs):
            if self.fail:
                raise ConnectionError("Temporary SQS network error")
            self.sent.append(kwargs)
            return {"MessageId": "sqs-msg-recovered-1"}

    flaky_sqs = FlakySqsClient()
    service = AwsNotificationService(
        repo=repo,
        queue_url="https://sqs.ap-south-1.amazonaws.com/123456789012/test-queue",
        sqs_client=flaky_sqs,
    )

    # First publish fails, but notification is preserved durably in outbox
    record = service.notify(
        "high_risk_detected",
        {"orderId": "ord-outbox-1", "risk": "high", "riskScore": 70},
        dedupe_key="outbox-key-1",
    )
    assert record["publishStatus"] == "publish_failed"
    assert "Temporary SQS network error" in record["lastError"]

    # When SQS recovers, recover_outbox publishes the pending item without data loss
    flaky_sqs.fail = False
    recovery = service.recover_outbox()
    assert recovery == {"checked": 1, "recovered": 1, "failed": 0}
    assert len(flaky_sqs.sent) == 1
    summary = repo.get_summary()
    assert summary["items"][0]["publishStatus"] == "enqueued"
    assert summary["items"][0]["sqsMessageId"] == "sqs-msg-recovered-1"


@mock_aws
def test_moto_aws_sqs_lambda_sns_dedupe_partial_batch_and_dlq(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    region = "ap-south-1"
    sqs = boto3.client("sqs", region_name=region)
    sns = boto3.client("sns", region_name=region)
    ddb = boto3.client("dynamodb", region_name=region)
    cw = boto3.client("cloudwatch", region_name=region)

    dlq_url = sqs.create_queue(QueueName="lastmileiq-test-dlq")["QueueUrl"]
    dlq_arn = sqs.get_queue_attributes(QueueUrl=dlq_url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
    queue_url = sqs.create_queue(
        QueueName="lastmileiq-test-queue",
        Attributes={
            "VisibilityTimeout": "1",
            "RedrivePolicy": json.dumps({"deadLetterTargetArn": dlq_arn, "maxReceiveCount": "3"}),
        },
    )["QueueUrl"]
    topic_arn = sns.create_topic(Name="lastmileiq-test-topic")["TopicArn"]
    cw.put_metric_alarm(
        AlarmName="lastmileiq-test-dlq-alarm",
        Namespace="AWS/SQS",
        MetricName="ApproximateNumberOfMessagesVisible",
        Statistic="Sum",
        Period=60,
        EvaluationPeriods=1,
        Threshold=1.0,
        ComparisonOperator="GreaterThanOrEqualToThreshold",
    )

    ddb.create_table(
        TableName="NotificationDedupeTest",
        AttributeDefinitions=[{"AttributeName": "dedupeKey", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "dedupeKey", "KeyType": "HASH"}],
        BillingMode="PAY_PER_REQUEST",
    )

    # Wire SQS -> SNS capture queue so we can verify SNS payloads delivered (without PII)
    sns_capture_url = sqs.create_queue(QueueName="sns-capture")["QueueUrl"]
    sns_capture_arn = sqs.get_queue_attributes(QueueUrl=sns_capture_url, AttributeNames=["QueueArn"])["Attributes"][
        "QueueArn"
    ]
    sns.subscribe(TopicArn=topic_arn, Protocol="sqs", Endpoint=sns_capture_arn)

    monkeypatch.setenv("SNS_TOPIC_ARN", topic_arn)
    monkeypatch.setenv("NOTIFICATION_DEDUPE_TABLE", "NotificationDedupeTest")
    monkeypatch.setenv("ALLOW_DEMO_FORCED_FAILURE", "true")
    monkeypatch.setenv("FORCE_NOTIFICATION_FAILURE", "false")

    db_path = (tmp_path / "moto_aws.db").as_posix()
    engine, session_factory = create_engine_and_session(f"sqlite:///{db_path}")
    init_db(engine)
    repo = SQLiteNotificationRepository(session_factory)

    aws_notif = AwsNotificationService(
        repo=repo,
        queue_url=queue_url,
        dlq_url=dlq_url,
        dlq_alarm_name="lastmileiq-test-dlq-alarm",
        region_name=region,
        enable_cloudwatch=True,
        allow_demo_forced_failure=True,
        sqs_client=sqs,
        cloudwatch_client=cw,
    )

    # 1. Enqueue 1 normal notification and 1 forced-fail notification
    aws_notif.notify(
        "high_risk_detected",
        {"orderId": "ord-aws-1", "risk": "high", "riskScore": 80, "contact": "9999999999"},
        dedupe_key="aws-dedupe-1",
    )
    aws_notif.notify(
        "high_risk_detected",
        {"orderId": "ord-aws-fail", "risk": "high", "riskScore": 90},
        dedupe_key="aws-dedupe-fail",
        force_fail=True,
    )

    status = aws_notif.get_reliability_status()
    assert status["isAws"] is True
    assert status["isSimulated"] is False
    assert status["awsMetrics"]["queueVisible"] == 2
    assert "dlqAlarmState" in status["awsMetrics"]

    # 2. Receive batch of 2 messages and invoke notification_lambda -> partial batch failure!
    received = sqs.receive_message(
        QueueUrl=queue_url, MaxNumberOfMessages=10, AttributeNames=["ApproximateReceiveCount"]
    )["Messages"]
    assert len(received) == 2

    sqs_event = {
        "Records": [
            {
                "messageId": msg["MessageId"],
                "body": msg["Body"],
                "attributes": msg.get("Attributes", {}),
            }
            for msg in received
        ]
    }
    ctx = SimpleNamespace(aws_request_id="moto-req-1")
    batch_res = notification_lambda_handler(sqs_event, ctx)
    assert len(batch_res["batchItemFailures"]) == 1

    # Delete succeeded message; let failed message retry 2 more times until Moto redrives to DLQ
    failed_ids = {f["itemIdentifier"] for f in batch_res["batchItemFailures"]}
    for msg in received:
        if msg["MessageId"] not in failed_ids:
            sqs.delete_message(QueueUrl=queue_url, ReceiptHandle=msg["ReceiptHandle"])

    # Verify SNS received sanitized message without contact PII
    captured = sqs.receive_message(QueueUrl=sns_capture_url, MaxNumberOfMessages=10)["Messages"]
    assert len(captured) == 1
    sns_envelope = json.loads(captured[0]["Body"])
    assert "9999999999" not in sns_envelope["Message"]
    assert "ord-aws-1" in sns_envelope["Message"]

    # Verify duplicate dedupeKey is skipped by Lambda without second SNS publish
    dup_res = notification_lambda_handler(
        {
            "Records": [
                {
                    "messageId": "dup-msg-id",
                    "body": json.dumps(
                        {
                            "eventType": "high_risk_detected",
                            "orderId": "ord-aws-1",
                            "dedupeKey": "aws-dedupe-1",
                            "payload": {"orderId": "ord-aws-1"},
                        }
                    ),
                    "attributes": {"ApproximateReceiveCount": "1"},
                }
            ]
        },
        ctx,
    )
    assert dup_res == {"batchItemFailures": []}
    assert "Messages" not in sqs.receive_message(QueueUrl=sns_capture_url, MaxNumberOfMessages=10)

    # Receive #2 and #3 on failed message -> after 3rd receive without delete, redriven to DLQ
    import time as pytime

    for _ in range(2):
        pytime.sleep(1.1)
        retry_msgs = sqs.receive_message(QueueUrl=queue_url, MaxNumberOfMessages=10).get("Messages", [])
        if retry_msgs:
            notification_lambda_handler(
                {
                    "Records": [
                        {"messageId": m["MessageId"], "body": m["Body"], "attributes": {}} for m in retry_msgs
                    ]
                },
                ctx,
            )

    pytime.sleep(1.1)
    # Trigger Moto redrive check on next receive
    _ = sqs.receive_message(QueueUrl=queue_url, MaxNumberOfMessages=10)
    dlq_msgs = sqs.receive_message(QueueUrl=dlq_url, MaxNumberOfMessages=10).get("Messages", [])
    assert len(dlq_msgs) == 1
    assert json.loads(dlq_msgs[0]["Body"])["orderId"] == "ord-aws-fail"
