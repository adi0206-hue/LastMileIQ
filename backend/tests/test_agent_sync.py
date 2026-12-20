"""Unit, API, and concurrency tests for Phase 4 delivery agent and offline sync APIs."""
from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "backend" / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from app import create_app
from config import Settings


def _make_client(tmp_path: Path, name: str = "phase4.db") -> TestClient:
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
    )
    app = create_app(settings)
    # Seed a second agent for cross-agent isolation tests
    app.state.registry.auth.ensure_user("agent-two", "AgentTwoPassword!1", "agent", "Second Agent")
    return TestClient(app)


def _login_headers(client: TestClient, username: str, password: str) -> dict[str, str]:
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['token']}"}


def _create_order(
    client: TestClient,
    owner_hdr: dict[str, str],
    *,
    name: str = "Agra Customer",
    slot: str = "09:00",
    day: str = "2026-12-20",
) -> dict:
    res = client.post(
        "/api/orders",
        json={
            "name": name,
            "contact": "9876543210",
            "address": "22 Taj Road, Agra",
            "lat": 27.18,
            "lng": 78.01,
            "date": day,
            "slotStart": slot,
            "sample": True,
        },
        headers=owner_hdr,
    )
    assert res.status_code == 201, res.text
    return res.json()


def test_agent_authorization_and_scoped_order_access(tmp_path: Path) -> None:
    with _make_client(tmp_path, name="agent_auth.db") as client:
        owner_hdr = _login_headers(client, "owner-demo", "OwnerTestPassword!1")
        agent1_hdr = _login_headers(client, "agent-demo", "AgentTestPassword!1")
        agent2_hdr = _login_headers(client, "agent-two", "AgentTwoPassword!1")

        # Unauthenticated rejected
        assert client.get("/api/agent/orders").status_code == 401
        assert client.post("/api/sync", json={"events": []}).status_code == 401

        # Owner cannot call agent-only endpoints; agent cannot call owner assignment endpoints
        assert client.get("/api/agent/orders", headers=owner_hdr).status_code == 403
        assert client.get("/api/agents", headers=agent1_hdr).status_code == 403

        agents = client.get("/api/agents", headers=owner_hdr).json()["agents"]
        assert {a["username"] for a in agents} == {"agent-demo", "agent-two"}

        o1 = _create_order(client, owner_hdr, name="For Agent 1")
        o2 = _create_order(client, owner_hdr, name="For Agent 2")
        o3 = _create_order(client, owner_hdr, name="Unassigned")

        assign1 = client.post(
            f"/api/orders/{o1['orderId']}/assign",
            json={"agentUsername": "agent-demo"},
            headers=owner_hdr,
        )
        assert assign1.status_code == 200
        assert assign1.json()["version"] == 2

        assign2 = client.post(
            f"/api/orders/{o2['orderId']}/assign",
            json={"agentUsername": "agent-two"},
            headers=owner_hdr,
        )
        assert assign2.status_code == 200

        # Each agent sees only their own assigned deliveries
        a1_orders = client.get("/api/agent/orders?date=2026-12-20", headers=agent1_hdr).json()
        assert [x["orderId"] for x in a1_orders["items"]] == [o1["orderId"]]
        assert a1_orders["counts"] == {"total": 1, "pending": 1, "dispatched": 0, "delivered": 0, "failed": 0}

        a2_orders = client.get("/api/agent/orders", headers=agent2_hdr).json()
        assert [x["orderId"] for x in a2_orders["items"]] == [o2["orderId"]]

        # Agent 1 cannot mutate Agent 2's order or an unassigned order via /api/sync
        unauth_sync = client.post(
            "/api/sync",
            json={
                "events": [
                    {
                        "eventId": str(uuid4()),
                        "orderId": o2["orderId"],
                        "expectedVersion": 2,
                        "action": "dispatch",
                        "reason": None,
                        "deviceTime": "2026-12-20T08:45:00+05:30",
                    },
                    {
                        "eventId": str(uuid4()),
                        "orderId": o3["orderId"],
                        "expectedVersion": 1,
                        "action": "dispatch",
                        "reason": None,
                        "deviceTime": "2026-12-20T08:46:00+05:30",
                    },
                ]
            },
            headers=agent1_hdr,
        )
        assert unauth_sync.status_code == 200
        body = unauth_sync.json()
        assert body["summary"] == {"applied": 0, "duplicate": 0, "conflict": 0, "rejected": 2}
        assert all(r["outcome"] == "rejected" for r in body["results"])


def test_ordered_offline_sync_deduplication_and_audit_events(tmp_path: Path) -> None:
    with _make_client(tmp_path, name="sync_dedupe.db") as client:
        owner_hdr = _login_headers(client, "owner-demo", "OwnerTestPassword!1")
        agent_hdr = _login_headers(client, "agent-demo", "AgentTestPassword!1")

        order = _create_order(client, owner_hdr, name="Sync Flow")
        assigned = client.post(
            f"/api/orders/{order['orderId']}/assign",
            json={"agentUsername": "agent-demo"},
            headers=owner_hdr,
        ).json()
        assert assigned["version"] == 2

        ev_dispatch = str(uuid4())
        ev_deliver = str(uuid4())

        # Deliberately send out-of-order array; server must process in deviceTime order
        sync_res = client.post(
            "/api/sync",
            json={
                "events": [
                    {
                        "eventId": ev_deliver,
                        "orderId": order["orderId"],
                        "expectedVersion": 3,
                        "action": "deliver",
                        "reason": None,
                        "deviceTime": "2026-12-20T09:30:00+05:30",
                    },
                    {
                        "eventId": ev_dispatch,
                        "orderId": order["orderId"],
                        "expectedVersion": 2,
                        "action": "dispatch",
                        "reason": None,
                        "deviceTime": "2026-12-20T08:50:00+05:30",
                    },
                ]
            },
            headers=agent_hdr,
        )
        assert sync_res.status_code == 200, sync_res.text
        body = sync_res.json()
        assert body["summary"] == {"applied": 2, "duplicate": 0, "conflict": 0, "rejected": 0}
        assert body["results"][0]["order"]["status"] == "dispatched"
        assert body["results"][1]["order"]["status"] == "delivered"
        assert body["results"][1]["order"]["version"] == 4

        # Re-sending the exact same eventIds returns 'duplicate' without mutating version
        retry_res = client.post(
            "/api/sync",
            json={
                "events": [
                    {
                        "eventId": ev_dispatch,
                        "orderId": order["orderId"],
                        "expectedVersion": 2,
                        "action": "dispatch",
                        "reason": None,
                        "deviceTime": "2026-12-20T08:50:00+05:30",
                    },
                    {
                        "eventId": ev_deliver,
                        "orderId": order["orderId"],
                        "expectedVersion": 3,
                        "action": "deliver",
                        "reason": None,
                        "deviceTime": "2026-12-20T09:30:00+05:30",
                    },
                ]
            },
            headers=agent_hdr,
        )
        assert retry_res.status_code == 200
        assert retry_res.json()["summary"] == {"applied": 0, "duplicate": 2, "conflict": 0, "rejected": 0}
        assert retry_res.json()["results"][0]["currentVersion"] == 4

        # Audit events persisted for created, assigned, status_dispatched, status_delivered
        events = client.app.state.registry.orders_repo.list_events(order["orderId"])
        assert [e["type"] for e in events] == ["created", "assigned", "status_dispatched", "status_delivered"]


def test_failure_reasons_increment_attempts_recalculate_risk_and_issue_reschedule_link(tmp_path: Path) -> None:
    with _make_client(tmp_path, name="sync_fail.db") as client:
        owner_hdr = _login_headers(client, "owner-demo", "OwnerTestPassword!1")
        agent_hdr = _login_headers(client, "agent-demo", "AgentTestPassword!1")

        # Provide live visibility (400m => +35 base) and clear 12:00 slot (1200m)
        client.post(
            "/api/simulate",
            json={"locationCell": "27.18,78.01", "date": "2026-12-20", "slotStart": "09:00", "visibilityM": 400},
            headers=owner_hdr,
        )
        client.post(
            "/api/simulate",
            json={"locationCell": "27.18,78.01", "date": "2026-12-20", "slotStart": "12:00", "visibilityM": 1200},
            headers=owner_hdr,
        )

        order = _create_order(client, owner_hdr, name="Fail Flow")
        client.post(
            f"/api/orders/{order['orderId']}/assign",
            json={"agentUsername": "agent-demo"},
            headers=owner_hdr,
        )

        # Invalid failure reason is rejected
        bad_reason = client.post(
            "/api/sync",
            json={
                "events": [
                    {
                        "eventId": str(uuid4()),
                        "orderId": order["orderId"],
                        "expectedVersion": 2,
                        "action": "fail",
                        "reason": "Vehicle breakdown",
                        "deviceTime": "2026-12-20T09:15:00+05:30",
                    }
                ]
            },
            headers=agent_hdr,
        )
        assert bad_reason.json()["summary"]["rejected"] == 1

        # Fail with 'Incorrect address' -> failedAttempts=1 (+10), incompleteAddress=True (+10), unconfirmed (+10), vis 400m (+35) => 65 (high)
        fail_res = client.post(
            "/api/sync",
            json={
                "events": [
                    {
                        "eventId": str(uuid4()),
                        "orderId": order["orderId"],
                        "expectedVersion": 2,
                        "action": "fail",
                        "reason": "Incorrect address",
                        "deviceTime": "2026-12-20T09:20:00+05:30",
                    }
                ]
            },
            headers=agent_hdr,
        )
        assert fail_res.status_code == 200
        res_item = fail_res.json()["results"][0]
        assert res_item["outcome"] == "applied"
        assert res_item["order"]["status"] == "failed"
        assert res_item["order"]["failedAttempts"] == 1
        assert res_item["order"]["incompleteAddress"] is True
        assert res_item["order"]["riskScore"] == 65
        assert res_item["order"]["risk"] == "high"
        assert res_item["rescheduleOffered"] is True
        assert res_item["rescheduleUrl"].startswith(f"/reschedule/{order['orderId']}?token=")

        # Customer can use the generated rescheduleUrl directly to move to 12:00
        raw_token = res_item["rescheduleUrl"].split("token=", 1)[1]
        pub = client.get(f"/api/reschedule/{order['orderId']}?token={raw_token}")
        assert pub.status_code == 200
        move = client.post(
            f"/api/reschedule/{order['orderId']}",
            json={"token": raw_token, "action": "reschedule", "newDate": "2026-12-20", "newSlotStart": "12:00"},
        )
        assert move.status_code == 200
        assert move.json()["order"]["status"] == "pending"
        assert move.json()["order"]["slotStart"] == "12:00"


def test_stale_offline_update_conflicts_and_concurrent_sync_prevents_overwrite(tmp_path: Path) -> None:
    with _make_client(tmp_path, name="sync_conflict.db") as client:
        owner_hdr = _login_headers(client, "owner-demo", "OwnerTestPassword!1")
        agent_hdr = _login_headers(client, "agent-demo", "AgentTestPassword!1")

        order = _create_order(client, owner_hdr, name="Concurrency Flow")
        client.post(
            f"/api/orders/{order['orderId']}/assign",
            json={"agentUsername": "agent-demo"},
            headers=owner_hdr,
        )

        # Two concurrent offline sync attempts race at expectedVersion=2: only one can apply
        def send_sync(action: str, reason: str | None = None) -> str:
            r = client.post(
                "/api/sync",
                json={
                    "events": [
                        {
                            "eventId": str(uuid4()),
                            "orderId": order["orderId"],
                            "expectedVersion": 2,
                            "action": action,
                            "reason": reason,
                            "deviceTime": "2026-12-20T09:10:00+05:30",
                        }
                    ]
                },
                headers=agent_hdr,
            )
            assert r.status_code == 200
            return r.json()["results"][0]["outcome"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda args: send_sync(*args), [("deliver", None), ("fail", "Heavy fog")]))

        assert sorted(outcomes) == ["applied", "conflict"]

        # Older offline update with stale expectedVersion=2 cannot overwrite server version 3
        stale_res = client.post(
            "/api/sync",
            json={
                "events": [
                    {
                        "eventId": str(uuid4()),
                        "orderId": order["orderId"],
                        "expectedVersion": 2,
                        "action": "dispatch",
                        "reason": None,
                        "deviceTime": "2026-12-20T08:55:00+05:30",
                    }
                ]
            },
            headers=agent_hdr,
        )
        assert stale_res.status_code == 200
        assert stale_res.json()["results"][0]["outcome"] == "conflict"
        assert stale_res.json()["results"][0]["currentVersion"] == 3
