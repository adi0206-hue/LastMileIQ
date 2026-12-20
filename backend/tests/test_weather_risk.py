"""Tests for Phase 2 weather integration, risk scoring boundaries, and local vs AWS Lambda adapters."""
from __future__ import annotations

import io
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "backend" / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from app import create_app
from config import Settings
from risk_engine import location_cell, score_order, slot_hour_key
from risk_lambda import lambda_handler
from services.risk_service import AwsLambdaRiskService, LocalRiskService

BASE_ORDER = {
    "orderId": "ord-1",
    "lat": 27.1767,
    "lng": 78.0081,
    "date": "2026-12-20",
    "slotStart": "09:00",
    "failedAttempts": 0,
    "customerConfirmed": True,
    "incompleteAddress": False,
}


def _make_client(tmp_path: Path, name: str = "phase2.db", **overrides) -> TestClient:
    db_path = (tmp_path / name).as_posix()
    settings = Settings(
        app_mode="local",
        database_url=f"sqlite:///{db_path}",
        auth_mode="local",
        auth_secret="test-only-hmac-secret",
        seed_demo_users=True,
        demo_owner_password="OwnerTestPassword!1",
        demo_agent_password="AgentTestPassword!1",
        enable_weather_scheduler=False,
        **overrides,
    )
    return TestClient(create_app(settings))


def _login_headers(client: TestClient, username: str, password: str) -> dict[str, str]:
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.json()['token']}"}


def test_risk_scoring_boundaries_and_caps() -> None:
    # Missing forecast must return unknown, never low.
    missing = score_order(BASE_ORDER, None)
    assert missing["risk"] == "unknown"
    assert missing["riskScore"] is None

    # Exact visibility boundaries: 199 (+60), 200 (+35), 500 (+35), 501 (+0).
    for vis, expected_score, expected_risk in [
        (199, 60, "high"),
        (200, 35, "medium"),
        (500, 35, "medium"),
        (501, 0, "low"),
    ]:
        res = score_order(BASE_ORDER, {"visibilityM": vis, "source": "live", "fetchedAt": "2026-12-20T00:00:00Z"})
        assert res["riskScore"] == expected_score
        assert res["risk"] == expected_risk

    # Additive risk factors & failed-attempt cap (+20 max) & total cap (100).
    medium_to_high = score_order(
        {
            **BASE_ORDER,
            "failedAttempts": 1,       # +10
            "customerConfirmed": False, # +10
            "incompleteAddress": True,  # +10
        },
        {"visibilityM": 300, "source": "live", "fetchedAt": "t"},  # +35 => 65
    )
    assert medium_to_high["riskScore"] == 65
    assert medium_to_high["risk"] == "high"

    capped = score_order(
        {
            **BASE_ORDER,
            "failedAttempts": 5,        # capped at +20
            "customerConfirmed": False, # +10
            "incompleteAddress": True,  # +10
        },
        {"visibilityM": 100, "source": "live", "fetchedAt": "t"},  # +60 => 100
    )
    assert capped["riskScore"] == 100
    assert capped["risk"] == "high"


def test_local_and_lambda_outputs_match_identically() -> None:
    local_service = LocalRiskService()
    ctx = SimpleNamespace(function_name="lastmileiq-RiskEngineFunction", aws_request_id="req-123")

    class InProcessLambdaClient:
        def invoke(self, FunctionName: str, InvocationType: str, Payload: bytes) -> dict:
            assert FunctionName == "lastmileiq-RiskEngineFunction"
            assert InvocationType == "RequestResponse"
            body = lambda_handler(json.loads(Payload.decode("utf-8")), ctx)
            return {"Payload": io.BytesIO(json.dumps(body).encode("utf-8"))}

    aws_service = AwsLambdaRiskService(
        function_name="lastmileiq-RiskEngineFunction",
        lambda_client=InProcessLambdaClient(),
    )

    order = {**BASE_ORDER, "failedAttempts": 1, "customerConfirmed": False}
    forecast = {"visibilityM": 180, "source": "live", "fetchedAt": "2026-12-20T03:00:00Z"}

    local_result, local_exec = local_service.score_one(order, forecast)
    aws_result, aws_exec = aws_service.score_one(order, forecast)

    assert local_result == aws_result
    assert local_exec["executedOn"] == "local"
    assert local_exec["isAws"] is False
    assert aws_exec["executedOn"] == "aws_lambda"
    assert aws_exec["isAws"] is True
    assert aws_exec["awsRequestId"] == "req-123"


def test_local_mode_does_not_import_or_initialize_boto3(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "boto3", None)
    with _make_client(tmp_path, name="no_boto3.db", risk_provider="local") as client:
        headers = _login_headers(client, "owner-demo", "OwnerTestPassword!1")
        created = client.post(
            "/api/orders",
            json={
                "name": "Local No Boto",
                "contact": "9876543210",
                "address": "Agra Cantt",
                "lat": 27.18,
                "lng": 78.01,
                "date": "2026-12-20",
                "slotStart": "09:00",
            },
            headers=headers,
        )
        assert created.status_code == 201
        sim = client.post(
            "/api/simulate",
            json={"locationCell": "27.18,78.01", "date": "2026-12-20", "slotStart": "09:00", "visibilityM": 150},
            headers=headers,
        )
        assert sim.status_code == 200
        assert sim.json()["riskExecution"]["executedOn"] == "local"


def test_aws_lambda_failure_and_explicit_fallback() -> None:
    class FailingLambdaClient:
        def invoke(self, **_kwargs):
            raise TimeoutError("Lambda read timed out")

    fallback_service = AwsLambdaRiskService(
        function_name="lastmileiq-RiskEngineFunction",
        allow_fallback=True,
        lambda_client=FailingLambdaClient(),
    )
    forecast = {"visibilityM": 190, "source": "live", "fetchedAt": "2026-12-20T03:00:00Z"}
    result, execution = fallback_service.score_one(BASE_ORDER, forecast)
    assert result["risk"] == "high"
    assert result["riskScore"] == 60
    assert execution["provider"] == "aws"
    assert execution["executedOn"] == "local_fallback"
    assert execution["isAws"] is False
    assert execution["fallbackUsed"] is True
    assert "TimeoutError" in execution["fallbackReason"]

    strict_service = AwsLambdaRiskService(
        function_name="lastmileiq-RiskEngineFunction",
        allow_fallback=False,
        lambda_client=FailingLambdaClient(),
    )
    with pytest.raises(RuntimeError, match="AWS Lambda risk invocation failed"):
        strict_service.score_one(BASE_ORDER, forecast)


def test_open_meteo_refresh_simulation_clear_and_stale_preservation(tmp_path: Path) -> None:
    with _make_client(tmp_path, name="weather.db", forecast_ttl_seconds=3600) as client:
        owner_headers = _login_headers(client, "owner-demo", "OwnerTestPassword!1")
        agent_headers = _login_headers(client, "agent-demo", "AgentTestPassword!1")

        # Agent forbidden from weather/simulate APIs
        assert client.get("/api/weather", headers=agent_headers).status_code == 403
        assert client.post("/api/simulate", json={"locationCell": "27.18,78.01"}, headers=agent_headers).status_code == 403

        # Create order with no forecast yet => unknown
        created = client.post(
            "/api/orders",
            json={
                "name": "Tajganj Customer",
                "contact": "9876543210",
                "address": "Tajganj, Agra",
                "lat": 27.176,
                "lng": 78.012,
                "date": "2026-12-20",
                "slotStart": "09:00",
            },
            headers=owner_headers,
        ).json()
        assert created["risk"] == "unknown"

        # Inject mock Open-Meteo HTTP transport returning clear visibility (1200m)
        def ok_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "hourly": {
                        "time": ["2026-12-20T09:00", "2026-12-20T12:00"],
                        "visibility": [1200.0, 450.0],
                    }
                },
            )

        client.app.state.registry.weather._http_client = httpx.Client(transport=httpx.MockTransport(ok_handler))
        weather_res = client.get("/api/weather?date=2026-12-20&refresh=true", headers=owner_headers)
        assert weather_res.status_code == 200
        w_body = weather_res.json()
        assert w_body["refresh"]["refreshedCells"] == ["27.18,78.01"]
        assert w_body["refresh"]["updatedOrders"] == 1

        orders_after_live = client.get("/api/orders?date=2026-12-20", headers=owner_headers).json()
        assert orders_after_live["counts"]["lowRisk"] == 1
        assert orders_after_live["items"][0]["risk"] == "low"
        assert orders_after_live["items"][0]["riskScore"] == 10  # 0 (vis>500) + 10 (unconfirmed)
        assert orders_after_live["items"][0]["forecastSource"] == "live"

        # Simulate dense fog (120m) => high risk, while preserving live forecast
        sim_res = client.post(
            "/api/simulate",
            json={"locationCell": "27.18,78.01", "date": "2026-12-20", "slotStart": "09:00", "visibilityM": 120},
            headers=owner_headers,
        )
        assert sim_res.status_code == 200
        assert sim_res.json()["updatedOrders"] == 1
        assert sim_res.json()["items"][0]["risk"] == "high"
        assert sim_res.json()["items"][0]["riskScore"] == 70
        assert sim_res.json()["items"][0]["forecastSource"] == "simulated"

        # Clear simulation => restores live forecast (1200m => low risk)
        clear_res = client.post(
            "/api/simulate",
            json={"locationCell": "27.18,78.01", "date": "2026-12-20", "slotStart": "09:00", "clear": True},
            headers=owner_headers,
        )
        assert clear_res.status_code == 200
        assert clear_res.json()["items"][0]["risk"] == "low"
        assert clear_res.json()["items"][0]["forecastSource"] == "live"

        # Force Open-Meteo failure and simulate TTL expiry => preserves last forecast as stale_cache
        def failing_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("Open-Meteo unreachable", request=request)

        client.app.state.registry.weather._http_client = httpx.Client(transport=httpx.MockTransport(failing_handler))
        # Set TTL into past to verify stale labelling
        client.app.state.registry.forecasts_repo.upsert_live_batch(
            "27.18,78.01",
            {"2026-12-20T09:00": 1200.0},
            fetched_at="2026-12-20T00:00:00+00:00",
            ttl=int(time.time()) - 60,
        )
        fail_refresh = client.post("/api/weather/refresh?date=2026-12-20", headers=owner_headers)
        assert fail_refresh.status_code == 200
        f_body = fail_refresh.json()
        assert f_body["preservedFallbackUsed"] is True
        assert len(f_body["failedCells"]) == 1

        orders_after_fail = client.get("/api/orders?date=2026-12-20", headers=owner_headers).json()
        assert orders_after_fail["items"][0]["risk"] == "low"
        assert orders_after_fail["items"][0]["forecastSource"] == "stale_cache"


def test_apscheduler_starts_and_registers_hourly_job(tmp_path: Path) -> None:
    db_path = (tmp_path / "sched.db").as_posix()
    settings = Settings(
        app_mode="local",
        database_url=f"sqlite:///{db_path}",
        auth_secret="test-only-hmac-secret",
        enable_weather_scheduler=True,
        weather_refresh_minutes=60,
    )
    app = create_app(settings)
    with TestClient(app):
        scheduler = app.state.scheduler
        assert scheduler is not None
        assert scheduler.running is True
        job = scheduler.get_job("hourly_weather_refresh")
        assert job is not None
