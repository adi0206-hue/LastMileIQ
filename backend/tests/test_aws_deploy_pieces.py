"""Lambda entrypoint (API Gateway HTTP API v2 events), .env loading, and the Cognito provisioning script."""
from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws

from aws_helpers import (  # noqa: E402
    REGION, ROOT_DIR, create_cognito_pool, create_tables_from_template, load_template, moto_signing_key_resolver,
)
from config import Settings, load_env_file  # noqa: E402
from services.cognito_auth import CognitoAuthService, CognitoUserDirectory  # noqa: E402


@pytest.fixture(autouse=True)
def _aws_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setattr(CognitoAuthService, "_signing_key", lambda self, token: moto_signing_key_resolver(token))


def _http_event(method: str, path: str, body: Any = None, headers: dict[str, str] | None = None, query: str = "") -> dict[str, Any]:
    return {
        "version": "2.0", "routeKey": "ANY /{proxy+}", "rawPath": path, "rawQueryString": query,
        "headers": {"content-type": "application/json", **(headers or {})},
        "requestContext": {
            "http": {"method": method, "path": path, "protocol": "HTTP/1.1", "sourceIp": "1.2.3.4", "userAgent": "t"},
            "stage": "$default",
        },
        "body": json.dumps(body) if body is not None else None, "isBase64Encoded": False,
    }


def test_lambda_handler_serves_fastapi_with_cognito_through_api_gateway_events(monkeypatch: pytest.MonkeyPatch) -> None:
    with mock_aws():
        tables = create_tables_from_template()
        pool_id, client_id = create_cognito_pool({"boss": ("Owner#Pass12345", "owner")})
        sqs = boto3.client("sqs", region_name=REGION)
        queue = sqs.create_queue(QueueName="q")["QueueUrl"]
        env = {
            "AWS_LAMBDA_FUNCTION_NAME": "api", "APP_MODE": "aws", "AUTH_MODE": "cognito", "STORAGE_BACKEND": "dynamodb",
            "ORDERS_TABLE": tables["Orders"], "SLOTS_TABLE": tables["Slots"], "EVENTS_TABLE": tables["OrderEvents"],
            "FORECASTS_TABLE": tables["Forecasts"], "NOTIFICATIONS_TABLE": tables["Notifications"],
            "IDEMPOTENCY_TABLE": tables["IdempotencyKeys"], "COGNITO_USER_POOL_ID": pool_id,
            "COGNITO_APP_CLIENT_ID": client_id, "RISK_PROVIDER": "local", "ROUTE_PROVIDER": "local",
            "NOTIFICATION_QUEUE_URL": queue, "ALLOWED_ORIGINS": "https://app.example.com",
        }
        for key, value in env.items():
            monkeypatch.setenv(key, value)

        sys.modules.pop("lambda_api", None)
        lambda_api = importlib.import_module("lambda_api")
        ctx = type("Ctx", (), {"aws_request_id": "r-1", "function_name": "api"})()

        health = lambda_api.handler(_http_event("GET", "/api/health"), ctx)
        assert health["statusCode"] == 200
        payload = json.loads(health["body"])
        assert payload["adapters"]["storage"]["backend"] == "dynamodb" and payload["awsEnabled"]["cognito"] is True

        # Scheduler must not run inside Lambda.
        settings = Settings.from_env()
        assert settings.enable_weather_scheduler is False and settings.enable_notification_worker is False

        assert lambda_api.handler(_http_event("GET", "/api/orders", query="date=2026-12-20"), ctx)["statusCode"] == 401

        login = lambda_api.handler(
            _http_event("POST", "/api/auth/login", {"username": "boss", "password": "Owner#Pass12345"}), ctx
        )
        assert login["statusCode"] == 200
        auth = {"authorization": f"Bearer {json.loads(login['body'])['token']}"}

        order = {"name": "Asha", "contact": "9876543210", "address": "Agra", "lat": 27.18, "lng": 78.01,
                 "date": "2026-12-20", "slotStart": "09:00"}
        created = lambda_api.handler(_http_event("POST", "/api/orders", order, auth), ctx)
        assert created["statusCode"] == 201, created["body"]
        listed = lambda_api.handler(_http_event("GET", "/api/orders", headers=auth, query="date=2026-12-20"), ctx)
        assert json.loads(listed["body"])["counts"]["total"] == 1

        preflight = lambda_api.handler(
            _http_event("OPTIONS", "/api/orders", headers={
                "origin": "https://app.example.com", "access-control-request-method": "POST",
                "access-control-request-headers": "authorization,content-type,idempotency-key",
            }), ctx,
        )
        assert preflight["statusCode"] == 200
        assert preflight["headers"]["access-control-allow-origin"] == "https://app.example.com"
        sys.modules.pop("lambda_api", None)


def test_dotenv_loader_sets_missing_vars_only_and_can_be_disabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# comment\nLMIQ_A=one\nexport LMIQ_B=\"two words\"\nLMIQ_C='three'\nLMIQ_KEEP=from_file\n\nbad line\n", encoding="utf-8"
    )
    for name in ("LMIQ_A", "LMIQ_B", "LMIQ_C"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LMIQ_KEEP", "from_env")
    loaded = load_env_file(env_file)
    assert sorted(loaded) == ["LMIQ_A", "LMIQ_B", "LMIQ_C"]
    assert (os.environ["LMIQ_A"], os.environ["LMIQ_B"], os.environ["LMIQ_C"]) == ("one", "two words", "three")
    assert os.environ["LMIQ_KEEP"] == "from_env"  # real environment wins
    assert load_env_file(tmp_path / "missing.env") == []

    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "fn")
    assert load_env_file(env_file) == []  # never read files inside Lambda
    for name in ("LMIQ_A", "LMIQ_B", "LMIQ_C"):
        monkeypatch.delenv(name, raising=False)


def test_create_cognito_user_script_creates_updates_and_moves_roles() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("create_cognito_user", ROOT_DIR / "scripts" / "create_cognito_user.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]

    with mock_aws():
        pool_id, client_id = create_cognito_pool({})
        base = ["--pool-id", pool_id, "--region", REGION, "--password", "Agent#Pass12345"]
        assert module.main([*base, "--username", "dev", "--role", "agent", "--name", "Dev Rider"]) == 0
        directory = CognitoUserDirectory(pool_id, region_name=REGION)
        assert [u.username for u in directory.list_by_role("agent")] == ["dev"]
        assert directory.list_by_role("agent")[0].display_name == "Dev Rider"

        # Re-running promotes the same user and moves them out of the old group.
        assert module.main([*base, "--username", "dev", "--role", "owner"]) == 0
        assert directory.list_by_role("agent") == []
        assert [u.username for u in directory.list_by_role("owner")] == ["dev"]

        auth = CognitoAuthService(user_pool_id=pool_id, app_client_id=client_id, region_name=REGION,
                                  signing_key_resolver=moto_signing_key_resolver)
        _, user = auth.authenticate("dev", "Agent#Pass12345")
        assert user.role == "owner"


def test_template_matches_what_the_application_expects() -> None:
    """Guards against code/template drift: indexes, env vars, IAM and Cognito flows the code relies on."""
    resources = load_template()["Resources"]
    orders_indexes = {g["IndexName"] for g in resources["Orders"]["Properties"]["GlobalSecondaryIndexes"]}
    assert {"DateSlotIndex", "AgentDateIndex", "StatusDateIndex"} <= orders_indexes
    assert {g["IndexName"] for g in resources["Notifications"]["Properties"]["GlobalSecondaryIndexes"]} == {"IdIndex"}
    assert resources["IdempotencyKeys"]["Properties"]["TimeToLiveSpecification"]["AttributeName"] == "ttl"
    assert resources["Forecasts"]["Properties"]["TimeToLiveSpecification"]["AttributeName"] == "ttl"

    api = resources["ApiFunction"]["Properties"]
    assert api["Handler"] == "lambda_api.handler"
    env = api["Environment"]["Variables"]
    required_env = {
        "APP_MODE", "AUTH_MODE", "STORAGE_BACKEND", "RISK_PROVIDER", "NOTIFICATION_PROVIDER", "ROUTE_PROVIDER",
        "NOTIFICATIONS_TABLE", "IDEMPOTENCY_TABLE", "COGNITO_USER_POOL_ID", "COGNITO_APP_CLIENT_ID",
        "RISK_LAMBDA_FUNCTION_NAME", "NOTIFICATION_QUEUE_URL", "NOTIFICATION_DLQ_URL",
    }
    assert required_env <= set(env)
    # Everything the template passes must satisfy Settings' own "missing config" check.
    cfg = Settings(
        app_mode="aws", auth_mode="cognito", storage_backend="dynamodb", risk_provider="aws",
        notification_provider="aws", route_provider="aws",
        orders_table="o", slots_table="s", events_table="e", forecasts_table="f",
        notifications_table="n", idempotency_table="i",
        cognito_user_pool_id="p", cognito_app_client_id="c", risk_lambda_function_name="r",
        notification_queue_url="q", route_calculator_name="c",
    )
    assert cfg.missing_aws_settings() == []

    actions = {a for stmt in api["Policies"][0]["Statement"] for a in ([stmt["Action"]] if isinstance(stmt["Action"], str) else stmt["Action"])}
    # Transactions need only the item-level actions below (no separate TransactWriteItems permission).
    for needed in ("dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:ConditionCheckItem", "dynamodb:Query", "lambda:InvokeFunction",
                   "sqs:SendMessage", "sqs:GetQueueAttributes", "cloudwatch:DescribeAlarms",
                   "cognito-idp:ListUsersInGroup", "cognito-idp:AdminListGroupsForUser", "cognito-idp:AdminGetUser",
                   "cognito-idp:ListUsers"):
        assert needed in actions, needed
    flows = resources["UserPoolClient"]["Properties"]["ExplicitAuthFlows"]
    assert "ALLOW_USER_PASSWORD_AUTH" in flows
    assert resources["NotificationQueue"]["Properties"]["RedrivePolicy"]["maxReceiveCount"] == 3
