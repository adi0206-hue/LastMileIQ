"""Unit and API tests for the modular LastMileIQ local backend foundation."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "backend" / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from app import create_app
from config import Settings
from db import create_engine_and_session, init_db
from services.auth_service import hash_password, verify_password

SAMPLE_ORDER = {
    "name": "Demo Customer",
    "contact": "9876543210",
    "address": "12 MG Road, Agra",
    "lat": 27.1767,
    "lng": 78.0081,
    "date": "2026-12-20",
    "slotStart": "09:00",
    "sample": True,
}


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    db_path = (tmp_path / "test_lastmileiq.db").as_posix()
    settings = Settings(
        app_mode="local",
        database_url=f"sqlite:///{db_path}",
        default_slot_capacity=8,
        auth_mode="local",
        auth_secret="test-only-hmac-secret",
        auth_token_ttl_seconds=3600,
        seed_demo_users=True,
        demo_owner_password="OwnerTestPassword!1",
        demo_agent_password="AgentTestPassword!1",
    )
    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _login(client: TestClient, username: str, password: str) -> str:
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200, res.text
    return res.json()["token"]


def test_database_tables_created(tmp_path: Path) -> None:
    db_path = (tmp_path / "schema_check.db").as_posix()
    engine, _ = create_engine_and_session(f"sqlite:///{db_path}")
    init_db(engine)
    tables = set(inspect(engine).get_table_names())
    assert {"users", "orders", "slots", "order_events", "forecasts", "notifications", "notification_dlq", "idempotency_keys"}.issubset(tables)


def test_password_hashing_and_verification() -> None:
    hashed = hash_password("StrongPass!2026")
    assert hashed.startswith("pbkdf2_sha256$")
    assert verify_password("StrongPass!2026", hashed)
    assert not verify_password("WrongPass!2026", hashed)
    assert not verify_password("StrongPass!2026", "malformed-hash")


def test_health_reports_local_adapters_without_aws(client: TestClient) -> None:
    res = client.get("/api/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["mode"] == "local"
    assert body["adapters"]["storage"] == {"backend": "sqlite", "isAws": False, "isSimulated": False}
    assert body["adapters"]["auth"] == {"backend": "local", "isAws": False, "isSimulated": False}
    assert body["adapters"]["risk"] == {"backend": "local_rule_engine", "isAws": False, "isSimulated": False}
    assert body["adapters"]["notifications"] == {
        "backend": "local_simulated_queue",
        "isAws": False,
        "isSimulated": True,
    }
    assert body["adapters"]["routes"] == {"backend": "local_haversine", "isAws": False, "isSimulated": True}
    assert not any(body["awsEnabled"].values())


def test_local_auth_login_me_logout_and_invalid_tokens(client: TestClient) -> None:
    bad = client.post("/api/auth/login", json={"username": "owner-demo", "password": "wrong"})
    assert bad.status_code == 401
    assert "error" in bad.json()

    token = _login(client, "owner-demo", "OwnerTestPassword!1")
    me = client.get("/api/auth/me", headers=_auth_header(token))
    assert me.status_code == 200
    assert me.json()["user"]["role"] == "owner"
    assert me.json()["user"]["authMode"] == "local"

    tampered = token[:-4] + "xxxx"
    assert client.get("/api/auth/me", headers=_auth_header(tampered)).status_code == 401
    assert client.get("/api/auth/me").status_code == 401

    logout_res = client.post("/api/auth/logout", headers=_auth_header(token))
    assert logout_res.status_code == 200
    assert logout_res.json() == {"ok": True}
    assert client.get("/api/auth/me", headers=_auth_header(token)).status_code == 401


def test_agent_forbidden_from_owner_endpoints(client: TestClient) -> None:
    agent_token = _login(client, "agent-demo", "AgentTestPassword!1")
    headers = _auth_header(agent_token)

    assert client.post("/api/orders", json=SAMPLE_ORDER, headers=headers).status_code == 403
    assert client.post("/api/orders/import", json={"csv": "a"}, headers=headers).status_code == 403
    assert client.get("/api/orders?date=2026-12-20", headers=headers).status_code == 403
    assert client.get("/api/orders/some-id", headers=headers).status_code == 403


def test_owner_order_lifecycle_slot_and_audit_event(client: TestClient) -> None:
    token = _login(client, "owner-demo", "OwnerTestPassword!1")
    headers = _auth_header(token)

    created_res = client.post("/api/orders", json=SAMPLE_ORDER, headers=headers)
    assert created_res.status_code == 201
    order = created_res.json()
    assert order["status"] == "pending"
    assert order["risk"] == "unknown"
    assert order["riskScore"] is None
    assert order["version"] == 1

    listed = client.get("/api/orders?date=2026-12-20", headers=headers)
    assert listed.status_code == 200
    assert listed.json()["counts"]["total"] == 1
    assert listed.json()["counts"]["delivered"] == 0
    assert listed.json()["counts"]["unknownRisk"] == 1
    assert len(listed.json()["items"]) == 1

    detail = client.get(f"/api/orders/{order['orderId']}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["orderId"] == order["orderId"]

    slot = client.app.state.registry.orders_repo.get_slot("2026-12-20", "09:00")
    assert slot == {"date": "2026-12-20", "slotStart": "09:00", "capacity": 8, "booked": 1}

    events = client.app.state.registry.orders_repo.list_events(order["orderId"])
    assert len(events) == 1
    assert events[0]["type"] == "created"

    missing = client.get("/api/orders/does-not-exist", headers=headers)
    assert missing.status_code == 404


def test_order_validation_returns_400_with_error_key(client: TestClient) -> None:
    token = _login(client, "owner-demo", "OwnerTestPassword!1")
    headers = _auth_header(token)

    bad_lat = client.post("/api/orders", json={**SAMPLE_ORDER, "lat": 91}, headers=headers)
    assert bad_lat.status_code == 400
    assert "error" in bad_lat.json()

    missing_field = client.post("/api/orders", json={"name": "Only Name"}, headers=headers)
    assert missing_field.status_code == 400
    assert "error" in missing_field.json()


def test_slot_capacity_atomic_enforcement(client: TestClient) -> None:
    token = _login(client, "owner-demo", "OwnerTestPassword!1")
    headers = _auth_header(token)

    for i in range(8):
        res = client.post(
            "/api/orders",
            json={**SAMPLE_ORDER, "name": f"Customer {i + 1}"},
            headers=headers,
        )
        assert res.status_code == 201

    overflow = client.post("/api/orders", json=SAMPLE_ORDER, headers=headers)
    assert overflow.status_code == 409
    assert overflow.json()["error"] == "Selected slot is full"

    slot = client.app.state.registry.orders_repo.get_slot("2026-12-20", "09:00")
    assert slot["booked"] == 8
    listed = client.get("/api/orders?date=2026-12-20", headers=headers)
    assert listed.json()["counts"]["total"] == 8


def test_csv_import_validation_and_sample_file(client: TestClient) -> None:
    token = _login(client, "owner-demo", "OwnerTestPassword!1")
    headers = _auth_header(token)

    bad_csv = "name,contact,address,lat,lng,date,slotStart\nA,0000000001,Demo,99,78,2026-12-20,09:00"
    bad_res = client.post("/api/orders/import", json={"csv": bad_csv, "sample": True}, headers=headers)
    assert bad_res.status_code == 400
    assert len(bad_res.json()["rows"]) == 1
    assert client.get("/api/orders?date=2026-12-20", headers=headers).json()["counts"]["total"] == 0

    csv_path = ROOT_DIR / "data" / "sample_orders.csv"
    ok_res = client.post(
        "/api/orders/import",
        json={"csv": csv_path.read_text(encoding="utf-8"), "sample": True},
        headers=headers,
    )
    assert ok_res.status_code == 200
    payload = ok_res.json()
    assert payload["created"] == 15
    assert payload["errors"] == []

    listed = client.get("/api/orders?date=2026-12-20", headers=headers)
    assert listed.json()["counts"]["total"] == 15
    assert listed.json()["counts"]["delivered"] == 0


def test_expired_token_is_rejected(tmp_path: Path) -> None:
    db_path = (tmp_path / "expiry.db").as_posix()
    settings = Settings(
        app_mode="local",
        database_url=f"sqlite:///{db_path}",
        auth_secret="test-only-hmac-secret",
        auth_token_ttl_seconds=60,
        seed_demo_users=True,
        demo_owner_password="OwnerTestPassword!1",
        demo_agent_password="AgentTestPassword!1",
    )
    app = create_app(settings)
    with TestClient(app) as c:
        token = _login(c, "owner-demo", "OwnerTestPassword!1")
        real_time = time.time
        try:
            time.time = lambda: real_time() + 120  # type: ignore[assignment]
            res = c.get("/api/auth/me", headers=_auth_header(token))
            assert res.status_code == 401
        finally:
            time.time = real_time  # type: ignore[assignment]


def test_non_local_mode_with_local_auth_requires_auth_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_MODE", "aws")
    monkeypatch.setenv("AUTH_MODE", "local")
    monkeypatch.delenv("AUTH_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="AUTH_SECRET"):
        Settings.from_env()


def test_aws_is_default_mode_and_reports_every_missing_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.endswith(("_TABLE", "_URL", "_NAME")) or name.startswith(("COGNITO_", "APP_MODE", "AUTH_", "RISK_", "ROUTE_", "NOTIFICATION_", "STORAGE_")):
            monkeypatch.delenv(name, raising=False)
    with pytest.raises(RuntimeError) as excinfo:
        Settings.from_env()
    message = str(excinfo.value)
    for required in (
        "ORDERS_TABLE", "SLOTS_TABLE", "EVENTS_TABLE", "FORECASTS_TABLE", "NOTIFICATIONS_TABLE",
        "IDEMPOTENCY_TABLE", "COGNITO_USER_POOL_ID", "COGNITO_APP_CLIENT_ID",
        "RISK_LAMBDA_FUNCTION_NAME", "NOTIFICATION_QUEUE_URL", "ROUTE_CALCULATOR_NAME",
    ):
        assert required in message


def test_local_mode_selects_all_local_adapters(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_MODE", "local")
    for name in ("AUTH_MODE", "STORAGE_BACKEND", "RISK_PROVIDER", "NOTIFICATION_PROVIDER", "ROUTE_PROVIDER"):
        monkeypatch.delenv(name, raising=False)
    cfg = Settings.from_env()
    assert (cfg.auth_mode, cfg.storage_backend, cfg.risk_provider, cfg.notification_provider, cfg.route_provider) == (
        "local", "sqlite", "local", "local", "local",
    )
    assert cfg.missing_aws_settings() == []


def test_init_db_and_seed_demo_users_scripts(tmp_path: Path) -> None:
    db_path = (tmp_path / "cli_seed.db").as_posix()
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{db_path}", "APP_MODE": "local", "AUTH_MODE": "local"}

    init_proc = subprocess.run(
        [sys.executable, str(ROOT_DIR / "scripts" / "init_db.py")],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "users" in init_proc.stdout
    assert "orders" in init_proc.stdout

    seed_proc = subprocess.run(
        [sys.executable, str(ROOT_DIR / "scripts" / "seed_demo_users.py")],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "owner-demo" in seed_proc.stdout
    assert "agent-demo" in seed_proc.stdout
