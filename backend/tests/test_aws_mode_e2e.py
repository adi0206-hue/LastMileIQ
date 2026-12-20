"""Full API in AWS mode (Cognito + DynamoDB + SQS + CloudWatch) against moto, tables built from template.yaml."""
from __future__ import annotations

import json
import time
from typing import Any, Iterator

import boto3
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

from aws_helpers import (  # noqa: E402
    REGION,
    create_cognito_pool,
    create_tables_from_template,
    moto_signing_key_resolver,
)
from app import create_app  # noqa: E402
from config import Settings  # noqa: E402
from services.cognito_auth import CognitoAuthService, CognitoUserDirectory  # noqa: E402
from services.interfaces import AuthenticationError  # noqa: E402

OWNER_PW = "Owner#Pass12345"
AGENT_PW = "Agent#Pass12345"


@pytest.fixture(autouse=True)
def _aws_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    # Verify moto-issued tokens against moto's real public key (no signature bypass).
    monkeypatch.setattr(CognitoAuthService, "_signing_key", lambda self, token: moto_signing_key_resolver(token))


@pytest.fixture
def aws_stack() -> Iterator[dict[str, Any]]:
    with mock_aws():
        tables = create_tables_from_template()
        pool_id, client_id = create_cognito_pool(
            {
                "boss": (OWNER_PW, "owner"),
                "rider": (AGENT_PW, "agent"),
                "rider2": (AGENT_PW, "agent"),
                "nogroup": (AGENT_PW, ""),
            }
        )
        sqs = boto3.client("sqs", region_name=REGION)
        dlq_url = sqs.create_queue(QueueName="dlq")["QueueUrl"]
        queue_url = sqs.create_queue(QueueName="queue")["QueueUrl"]
        yield {
            "tables": tables, "pool_id": pool_id, "client_id": client_id,
            "queue_url": queue_url, "dlq_url": dlq_url, "sqs": sqs,
        }


def _settings(stack: dict[str, Any], **overrides: Any) -> Settings:
    t = stack["tables"]
    base = dict(
        app_mode="aws", auth_mode="cognito", storage_backend="dynamodb",
        orders_table=t["Orders"], slots_table=t["Slots"], events_table=t["OrderEvents"],
        forecasts_table=t["Forecasts"], notifications_table=t["Notifications"],
        idempotency_table=t["IdempotencyKeys"],
        cognito_user_pool_id=stack["pool_id"], cognito_app_client_id=stack["client_id"],
        risk_provider="local", notification_provider="aws",
        notification_queue_url=stack["queue_url"], notification_dlq_url=stack["dlq_url"],
        route_provider="local", enable_aws_cloudwatch=False,
        enable_weather_scheduler=False, enable_notification_worker=False,
        aws_region=REGION,
    )
    base.update(overrides)
    return Settings(**base)


@pytest.fixture
def client(aws_stack: dict[str, Any]) -> Iterator[TestClient]:
    with TestClient(create_app(_settings(aws_stack))) as c:
        yield c


def _login(client: TestClient, username: str, password: str) -> dict[str, str]:
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['token']}"}


def _order_payload(slot: str = "09:00", day: str = "2026-12-20") -> dict[str, Any]:
    return {
        "name": "Asha Verma", "contact": "9876543210", "address": "15 Fatehabad Road, Agra",
        "lat": 27.1767, "lng": 78.0081, "date": day, "slotStart": slot, "sample": True,
    }


def test_health_reports_every_aws_adapter_active(client: TestClient) -> None:
    body = client.get("/api/health").json()
    assert body["adapters"]["storage"]["backend"] == "dynamodb"
    assert body["adapters"]["auth"]["backend"] == "cognito"
    assert body["adapters"]["notifications"]["isAws"] is True
    assert body["awsEnabled"]["dynamodb"] is True and body["awsEnabled"]["cognito"] is True
    assert body["awsEnabled"]["sqsSns"] is True


def test_cognito_login_me_logout_and_rejections(client: TestClient) -> None:
    res = client.post("/api/auth/login", json={"username": "boss", "password": OWNER_PW})
    assert res.status_code == 200
    body = res.json()
    assert body["user"]["role"] == "owner" and body["user"]["username"] == "boss"
    assert body["user"]["authMode"] == "cognito"

    headers = {"Authorization": f"Bearer {body['token']}"}
    me = client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200 and me.json()["user"]["id"] == body["user"]["id"]

    assert client.post("/api/auth/login", json={"username": "boss", "password": "Wrong#Pass12345"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "ghost", "password": OWNER_PW}).status_code == 401
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/auth/me", headers={"Authorization": "Bearer not.a.jwt"}).status_code == 401
    # Valid Cognito user without an owner/agent group gets no access.
    res = client.post("/api/auth/login", json={"username": "nogroup", "password": AGENT_PW})
    assert res.status_code == 401 and "group" in res.json()["error"]
    assert client.post("/api/auth/logout", headers=headers).json() == {"ok": True}


def test_token_verification_rejects_tampered_wrong_client_and_id_tokens(aws_stack: dict[str, Any]) -> None:
    import jwt

    idp = boto3.client("cognito-idp", region_name=REGION)
    other_client = idp.create_user_pool_client(
        UserPoolId=aws_stack["pool_id"], ClientName="other", ExplicitAuthFlows=["ALLOW_USER_PASSWORD_AUTH"]
    )["UserPoolClient"]["ClientId"]
    auth = lambda cid: CognitoAuthService(  # noqa: E731
        user_pool_id=aws_stack["pool_id"], app_client_id=cid, region_name=REGION,
        signing_key_resolver=moto_signing_key_resolver,
    )
    real = auth(aws_stack["client_id"])
    token, user = real.authenticate("boss", OWNER_PW)
    assert user.role == "owner"

    with pytest.raises(AuthenticationError, match="not issued for this application"):
        auth(other_client).verify_token(token)

    header, payload, sig = token.split(".")
    tampered = jwt.api_jws.base64url_encode(
        json.dumps({**jwt.decode(token, options={"verify_signature": False}), "cognito:groups": ["owner"], "sub": "evil"}).encode()
    ).decode()
    with pytest.raises(AuthenticationError):
        real.verify_token(f"{header}.{tampered}.{sig}")

    wrong_issuer = CognitoAuthService(
        user_pool_id="ap-south-1_OTHERPOOL", app_client_id=aws_stack["client_id"], region_name=REGION,
        signing_key_resolver=moto_signing_key_resolver,
    )
    with pytest.raises(AuthenticationError):
        wrong_issuer.verify_token(token)

    id_token = idp.initiate_auth(
        ClientId=aws_stack["client_id"], AuthFlow="USER_PASSWORD_AUTH",
        AuthParameters={"USERNAME": "boss", "PASSWORD": OWNER_PW},
    )["AuthenticationResult"]["IdToken"]
    with pytest.raises(AuthenticationError, match="Access token required"):
        real.verify_token(id_token)

    expired = jwt.encode(
        {**jwt.decode(token, options={"verify_signature": False}), "exp": int(time.time()) - 5}, "x", algorithm="HS256"
    )
    with pytest.raises(AuthenticationError):
        real.verify_token(expired)  # wrong alg is rejected before anything else


def test_cognito_user_directory_lists_and_resolves_agents(aws_stack: dict[str, Any]) -> None:
    directory = CognitoUserDirectory(aws_stack["pool_id"], region_name=REGION)
    agents = directory.list_by_role("agent")
    assert [a.username for a in agents] == ["rider", "rider2"]
    assert all(a.role == "agent" and a.display_name for a in agents)

    by_name = directory.get_by_username("rider")
    assert by_name.role == "agent" and by_name.id == agents[0].id
    assert directory.get_by_id(by_name.id).username == "rider"
    assert directory.get_by_username("boss").role == "owner"
    assert directory.get_by_username("ghost") is None
    assert directory.get_by_id("00000000-0000-0000-0000-000000000000") is None
    assert directory.list_by_role("nonsense") == []


def test_owner_workflow_on_dynamodb_idempotency_slots_and_role_enforcement(client: TestClient) -> None:
    owner = _login(client, "boss", OWNER_PW)
    agent = _login(client, "rider", AGENT_PW)

    assert client.post("/api/orders", json=_order_payload(), headers=agent).status_code == 403
    assert client.get("/api/orders?date=2026-12-20").status_code == 401

    first = client.post("/api/orders", json=_order_payload(), headers={**owner, "Idempotency-Key": "k-1"})
    assert first.status_code == 201, first.text
    replay = client.post("/api/orders", json=_order_payload(), headers={**owner, "Idempotency-Key": "k-1"})
    assert replay.status_code == 201 and replay.headers.get("x-idempotent-replay") == "true"
    assert replay.json()["orderId"] == first.json()["orderId"]
    conflict = client.post("/api/orders", json=_order_payload(slot="12:00"), headers={**owner, "Idempotency-Key": "k-1"})
    assert conflict.status_code == 409

    listing = client.get("/api/orders?date=2026-12-20", headers=owner).json()
    assert listing["counts"]["total"] == 1
    oid = first.json()["orderId"]
    assert client.get(f"/api/orders/{oid}", headers=owner).json()["orderId"] == oid
    assert client.get("/api/orders/missing", headers=owner).status_code == 404

    csv_text = (
        "name,contact,address,lat,lng,date,slotStart\n"
        "A,9876543210,Agra,27.18,78.01,2026-12-20,12:00\nB,9876543211,Agra,27.19,78.02,2026-12-20,15:00\n"
    )
    imp = client.post("/api/orders/import", json={"csv": csv_text, "sample": True}, headers=owner)
    assert imp.status_code == 200 and imp.json()["created"] == 2
    assert client.get("/api/orders?date=2026-12-20", headers=owner).json()["counts"]["total"] == 3


def test_fog_simulation_notifies_via_sqs_and_reliability_endpoint_reports_aws(
    client: TestClient, aws_stack: dict[str, Any]
) -> None:
    owner = _login(client, "boss", OWNER_PW)
    order = client.post("/api/orders", json=_order_payload(), headers=owner).json()
    sim = client.post(
        "/api/simulate",
        json={"locationCell": "27.18,78.01", "date": "2026-12-20", "slotStart": "09:00", "visibilityM": 120},
        headers=owner,
    )
    assert sim.status_code == 200, sim.text
    assert sim.json()["items"][0]["risk"] == "high"

    messages = aws_stack["sqs"].receive_message(QueueUrl=aws_stack["queue_url"], MaxNumberOfMessages=10).get("Messages", [])
    bodies = [json.loads(m["Body"]) for m in messages]
    assert any(b["eventType"] == "high_risk_detected" and b["orderId"] == order["orderId"] for b in bodies)
    assert all("contact" not in json.dumps(b) and "address" not in json.dumps(b) for b in bodies)

    status = client.get("/api/notifications", headers=owner).json()
    assert status["provider"] == "aws" and status["isAws"] is True and status["isSimulated"] is False
    assert status["counts"]["enqueuedSqs"] >= 1
    assert status["items"][0]["sqsMessageId"]


def test_notification_publish_failure_is_kept_in_dynamodb_outbox_and_recovered(
    aws_stack: dict[str, Any],
) -> None:
    bad = _settings(aws_stack, notification_queue_url=aws_stack["queue_url"] + "-missing")
    with TestClient(create_app(bad)) as client:
        owner = _login(client, "boss", OWNER_PW)
        res = client.post("/api/notifications/test", json={"orderId": "o-1", "eventType": "high_risk_detected"}, headers=owner)
        assert res.status_code == 200 and res.json()["notification"]["publishStatus"] == "publish_failed"
        assert client.get("/api/notifications", headers=owner).json()["counts"]["outboxRecoverable"] == 1

    good = _settings(aws_stack)
    with TestClient(create_app(good)) as client:
        owner = _login(client, "boss", OWNER_PW)
        done = client.post("/api/notifications/process", headers=owner).json()
        assert done["outbox"]["recovered"] == 1 and done["outbox"]["failed"] == 0
        assert client.get("/api/notifications", headers=owner).json()["counts"]["outboxRecoverable"] == 0


def test_cloudwatch_and_sqs_metrics_when_enabled(aws_stack: dict[str, Any]) -> None:
    cw = boto3.client("cloudwatch", region_name=REGION)
    cw.put_metric_alarm(
        AlarmName="dlq-alarm", Namespace="AWS/SQS", MetricName="ApproximateNumberOfMessagesVisible",
        Statistic="Sum", Period=60, EvaluationPeriods=1, Threshold=1, ComparisonOperator="GreaterThanOrEqualToThreshold",
        Dimensions=[{"Name": "QueueName", "Value": "dlq"}],
    )
    cfg = _settings(aws_stack, enable_aws_cloudwatch=True, notification_dlq_alarm_name="dlq-alarm")
    with TestClient(create_app(cfg)) as client:
        owner = _login(client, "boss", OWNER_PW)
        metrics = client.get("/api/notifications", headers=owner).json()["awsMetrics"]
        assert metrics["source"] == "aws_sqs_cloudwatch"
        assert metrics["dlqVisible"] == 0 and metrics["dlqAlarmState"] in {"OK", "INSUFFICIENT_DATA", "ALARM"}


def test_agent_assignment_offline_sync_and_customer_reschedule_on_dynamodb(client: TestClient) -> None:
    owner = _login(client, "boss", OWNER_PW)
    agent = _login(client, "rider", AGENT_PW)
    other_agent = _login(client, "rider2", AGENT_PW)

    agents = client.get("/api/agents", headers=owner).json()["agents"]
    assert [a["username"] for a in agents] == ["rider", "rider2"]
    assert client.get("/api/agents", headers=agent).status_code == 403

    order = client.post("/api/orders", json=_order_payload(), headers=owner).json()
    oid = order["orderId"]
    assign = client.post(f"/api/orders/{oid}/assign", json={"agentUsername": "rider"}, headers=owner)
    assert assign.status_code == 200, assign.text
    assert assign.json()["agentId"] == agents[0]["id"] and assign.json()["version"] == 2
    bad_target = client.post(f"/api/orders/{oid}/assign", json={"agentUsername": "boss"}, headers=owner)
    assert bad_target.status_code == 400  # an owner is not an agent

    mine = client.get("/api/agent/orders?date=2026-12-20", headers=agent).json()
    assert [o["orderId"] for o in mine["items"]] == [oid]
    assert client.get("/api/agent/orders?date=2026-12-20", headers=other_agent).json()["items"] == []

    def sync(headers: dict[str, str], event_id: str, version: int, action: str, reason: str | None = None) -> dict[str, Any]:
        res = client.post(
            "/api/sync",
            json={"events": [{"eventId": event_id, "orderId": oid, "expectedVersion": version, "action": action,
                              "reason": reason, "deviceTime": "2026-12-20T08:00:00+05:30"}]},
            headers=headers,
        )
        assert res.status_code == 200, res.text
        return res.json()["results"][0]

    assert sync(other_agent, "x1", 2, "dispatch")["outcome"] == "rejected"
    applied = sync(agent, "e1", 2, "dispatch")
    assert applied["outcome"] == "applied" and applied["order"]["status"] == "dispatched"
    assert sync(agent, "e1", 2, "dispatch")["outcome"] == "duplicate"
    assert sync(agent, "e2", 2, "deliver")["outcome"] == "conflict"

    failed = sync(agent, "e3", 3, "fail", "incorrect_address")
    assert failed["outcome"] == "applied" and failed["rescheduleOffered"] is True
    token = failed["rescheduleUrl"].split("token=")[1]

    # Public customer portal: no login, token only.
    portal = client.get(f"/api/reschedule/{oid}?token={token}")
    assert portal.status_code == 200 and "contact" not in portal.json()
    assert client.get(f"/api/reschedule/{oid}?token=bad").status_code == 403

    new_slot = next(r for r in portal.json()["recommendations"] if r["remainingCapacity"] > 0)
    done = client.post(
        f"/api/reschedule/{oid}",
        json={"token": token, "action": "reschedule", "newDate": new_slot["date"], "newSlotStart": new_slot["slotStart"],
              "address": "22 Taj Road, Agra", "lat": 27.17, "lng": 78.04},
        headers={},
    )
    assert done.status_code == 200, done.text
    again = client.post(f"/api/reschedule/{oid}", json={"token": token, "action": "confirm"})
    assert again.status_code == 403  # single-use token

    final = client.get(f"/api/orders/{oid}", headers=owner).json()
    assert (final["date"], final["slotStart"]) == (new_slot["date"], new_slot["slotStart"])
    assert final["address"] == "22 Taj Road, Agra" and final["incompleteAddress"] is False and final["status"] == "pending"


def test_aws_lambda_risk_and_location_adapters_fall_back_visibly_when_unreachable(aws_stack: dict[str, Any]) -> None:
    cfg = _settings(
        aws_stack, risk_provider="aws", risk_lambda_function_name="does-not-exist",
        route_provider="aws", route_calculator_name="no-calculator",
    )
    with TestClient(create_app(cfg)) as client:
        owner = _login(client, "boss", OWNER_PW)
        client.post("/api/orders", json=_order_payload(), headers=owner)
        sim = client.post(
            "/api/simulate",
            json={"locationCell": "27.18,78.01", "date": "2026-12-20", "slotStart": "09:00", "visibilityM": 100},
            headers=owner,
        ).json()
        assert sim["items"][0]["risk"] == "high"  # scoring still works
        assert sim["riskExecution"]["fallbackUsed"] is True and sim["riskExecution"]["provider"] == "aws"

        agents = client.get("/api/agents", headers=owner).json()["agents"]
        route = client.post("/api/routes/plan", json={"date": "2026-12-20", "agentId": agents[0]["id"]}, headers=owner)
        assert route.status_code == 200, route.text
        assert route.json()["fallbackUsed"] is True and route.json()["isAws"] is False


def test_incomplete_aws_configuration_fails_fast_with_actionable_message(aws_stack: dict[str, Any]) -> None:
    cfg = _settings(aws_stack, notifications_table="", cognito_app_client_id="")
    assert cfg.missing_aws_settings() == ["NOTIFICATIONS_TABLE", "COGNITO_APP_CLIENT_ID"]
    with pytest.raises(RuntimeError, match="NOTIFICATIONS_TABLE"):
        create_app(cfg)
