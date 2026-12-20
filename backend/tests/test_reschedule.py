"""Unit, API, and concurrency tests for Phase 3 slot recommendations and rescheduling."""
from __future__ import annotations

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "backend" / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from app import create_app
from config import Settings
from services.reschedule_service import hash_reschedule_token


def _make_client(tmp_path: Path, name: str = "phase3.db", **overrides) -> TestClient:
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
        **overrides,
    )
    return TestClient(create_app(settings))


def _login_headers(client: TestClient, username: str, password: str) -> dict[str, str]:
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.json()['token']}"}


def _create_order(
    client: TestClient,
    headers: dict[str, str],
    *,
    name: str = "Agra Customer",
    slot: str = "09:00",
    day: str = "2026-12-20",
    lat: float = 27.18,
    lng: float = 78.01,
) -> dict:
    res = client.post(
        "/api/orders",
        json={
            "name": name,
            "contact": "9876543210",
            "address": "15 Fatehabad Road, Agra",
            "lat": lat,
            "lng": lng,
            "date": day,
            "slotStart": slot,
            "sample": True,
        },
        headers=headers,
    )
    assert res.status_code == 201, res.text
    return res.json()


def _simulate_visibility(
    client: TestClient,
    headers: dict[str, str],
    *,
    slot: str,
    visibility_m: float,
    day: str = "2026-12-20",
    cell: str = "27.18,78.01",
) -> None:
    res = client.post(
        "/api/simulate",
        json={"locationCell": cell, "date": day, "slotStart": slot, "visibilityM": visibility_m},
        headers=headers,
    )
    assert res.status_code == 200, res.text


def test_only_high_risk_gets_link_and_raw_token_never_stored(tmp_path: Path) -> None:
    with _make_client(tmp_path, name="token_security.db") as client:
        owner_hdr = _login_headers(client, "owner-demo", "OwnerTestPassword!1")
        agent_hdr = _login_headers(client, "agent-demo", "AgentTestPassword!1")

        order = _create_order(client, owner_hdr, slot="09:00")
        # Unknown risk order cannot get a reschedule link
        not_high = client.post(f"/api/orders/{order['orderId']}/reschedule-link", headers=owner_hdr)
        assert not_high.status_code == 400

        # Agent forbidden
        assert client.post(f"/api/orders/{order['orderId']}/reschedule-link", headers=agent_hdr).status_code == 403

        # Make order high risk
        _simulate_visibility(client, owner_hdr, slot="09:00", visibility_m=120)
        link_res = client.post(f"/api/orders/{order['orderId']}/reschedule-link", headers=owner_hdr)
        assert link_res.status_code == 200
        link_body = link_res.json()
        raw_token = link_body["token"]
        assert len(raw_token) >= 32
        assert link_body["rescheduleUrl"] == f"/reschedule/{order['orderId']}?token={raw_token}"

        # DB stores SHA-256 hash only, never raw token
        raw_record = client.app.state.registry.orders_repo.get_reschedule_record(order["orderId"])
        assert raw_record["rescheduleTokenHash"] == hash_reschedule_token(raw_token)
        assert raw_record["rescheduleTokenHash"] != raw_token

        # Public view whitelists minimal fields (no contact or hash)
        pub_res = client.get(f"/api/reschedule/{order['orderId']}?token={raw_token}")
        assert pub_res.status_code == 200
        pub_body = pub_res.json()
        assert "contact" not in pub_body
        assert "rescheduleTokenHash" not in pub_body
        assert pub_body["customerName"] == "Agra Customer"


def test_recommendations_rank_visibility_capacity_and_exclude_full_slots(tmp_path: Path) -> None:
    with _make_client(tmp_path, name="recommendations.db") as client:
        owner_hdr = _login_headers(client, "owner-demo", "OwnerTestPassword!1")

        # High-risk order at 09:00
        order = _create_order(client, owner_hdr, name="Target Order", slot="09:00")
        _simulate_visibility(client, owner_hdr, slot="09:00", visibility_m=110)

        # Fill 18:00 completely (8 orders) so it must be excluded from recommendations
        for i in range(8):
            _create_order(client, owner_hdr, name=f"Full Slot {i}", slot="18:00")

        # Set forecasts: 12:00 is clear (950m), 15:00 is moderate (350m), next day 09:00 is unknown
        _simulate_visibility(client, owner_hdr, slot="12:00", visibility_m=950)
        _simulate_visibility(client, owner_hdr, slot="15:00", visibility_m=350)

        token = client.post(f"/api/orders/{order['orderId']}/reschedule-link", headers=owner_hdr).json()["token"]
        recs = client.get(f"/api/reschedule/{order['orderId']}?token={token}").json()["recommendations"]

        rec_pairs = [(r["date"], r["slotStart"]) for r in recs]
        assert ("2026-12-20", "09:00") not in rec_pairs  # current slot excluded
        assert ("2026-12-20", "18:00") not in rec_pairs  # full slot excluded
        assert rec_pairs[0] == ("2026-12-20", "12:00")   # best visibility first (950m)
        assert rec_pairs[1] == ("2026-12-20", "15:00")   # second best visibility (350m)
        assert recs[0]["betterVisibility"] is True
        assert recs[2]["visibilityStatus"] == "unknown"


def test_invalid_wrong_order_expired_and_reused_tokens(tmp_path: Path) -> None:
    with _make_client(tmp_path, name="token_errors.db") as client:
        owner_hdr = _login_headers(client, "owner-demo", "OwnerTestPassword!1")
        o1 = _create_order(client, owner_hdr, name="Order One", slot="09:00")
        o2 = _create_order(client, owner_hdr, name="Order Two", slot="09:00")
        _simulate_visibility(client, owner_hdr, slot="09:00", visibility_m=100)

        t1 = client.post(f"/api/orders/{o1['orderId']}/reschedule-link", headers=owner_hdr).json()["token"]
        t2 = client.post(f"/api/orders/{o2['orderId']}/reschedule-link", headers=owner_hdr).json()["token"]

        # Missing or bad token => 403
        assert client.get(f"/api/reschedule/{o1['orderId']}").status_code == 403
        assert client.get(f"/api/reschedule/{o1['orderId']}?token=invalid").status_code == 403
        # Wrong order token => 403
        assert client.get(f"/api/reschedule/{o1['orderId']}?token={t2}").status_code == 403
        assert client.post(
            f"/api/reschedule/{o1['orderId']}",
            json={"token": t2, "action": "confirm"},
        ).status_code == 403

        # Confirm consumes token t1; repeated submission fails with 403
        ok = client.post(
            f"/api/reschedule/{o1['orderId']}",
            json={"token": t1, "action": "confirm"},
        )
        assert ok.status_code == 200
        assert ok.json()["order"]["customerConfirmed"] is True
        assert ok.json()["order"]["version"] == 2
        # Slot booking did not double-book (remains 2 for o1 + o2)
        assert client.app.state.registry.orders_repo.get_slot("2026-12-20", "09:00")["booked"] == 2

        replay = client.post(
            f"/api/reschedule/{o1['orderId']}",
            json={"token": t1, "action": "confirm"},
        )
        assert replay.status_code == 403

        # Expired token => 410
        past_expiry = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        client.app.state.registry.orders_repo.set_reschedule_token(
            o2["orderId"], hash_reschedule_token(t2), past_expiry, "test"
        )
        assert client.get(f"/api/reschedule/{o2['orderId']}?token={t2}").status_code == 410
        assert client.post(
            f"/api/reschedule/{o2['orderId']}",
            json={"token": t2, "action": "confirm"},
        ).status_code == 410


def test_atomic_reschedule_updates_slots_risk_audit_and_tracks_rescheduled(tmp_path: Path) -> None:
    with _make_client(tmp_path, name="atomic_reschedule.db") as client:
        owner_hdr = _login_headers(client, "owner-demo", "OwnerTestPassword!1")
        order = _create_order(client, owner_hdr, slot="09:00")
        _simulate_visibility(client, owner_hdr, slot="09:00", visibility_m=100)
        _simulate_visibility(client, owner_hdr, slot="12:00", visibility_m=1500)

        token = client.post(f"/api/orders/{order['orderId']}/reschedule-link", headers=owner_hdr).json()["token"]

        # Same-slot reschedule must be rejected (use confirm instead)
        same_slot = client.post(
            f"/api/reschedule/{order['orderId']}",
            json={"token": token, "action": "reschedule", "newDate": "2026-12-20", "newSlotStart": "09:00"},
        )
        assert same_slot.status_code == 400

        # Valid reschedule to 12:00 (clear visibility)
        res = client.post(
            f"/api/reschedule/{order['orderId']}",
            json={"token": token, "action": "reschedule", "newDate": "2026-12-20", "newSlotStart": "12:00"},
        )
        assert res.status_code == 200
        updated = res.json()["order"]
        assert updated["date"] == "2026-12-20"
        assert updated["slotStart"] == "12:00"
        assert updated["risk"] == "low"
        assert updated["riskScore"] == 0
        assert updated["customerConfirmed"] is True
        assert updated["rescheduledAt"] is not None
        assert updated["version"] == 2

        # Old slot released (0), new slot reserved (1)
        repo = client.app.state.registry.orders_repo
        assert repo.get_slot("2026-12-20", "09:00")["booked"] == 0
        assert repo.get_slot("2026-12-20", "12:00")["booked"] == 1

        # Audit events include created, reschedule_link_issued, rescheduled
        event_types = [e["type"] for e in repo.list_events(order["orderId"])]
        assert event_types == ["created", "reschedule_link_issued", "rescheduled"]

        # Owner listing tracks rescheduled count
        listed = client.get("/api/orders?date=2026-12-20", headers=owner_hdr).json()
        assert listed["counts"]["rescheduled"] == 1


def test_address_correction_requires_valid_coordinates_and_recalculates_risk(tmp_path: Path) -> None:
    with _make_client(tmp_path, name="address_corr.db") as client:
        owner_hdr = _login_headers(client, "owner-demo", "OwnerTestPassword!1")
        order = _create_order(client, owner_hdr, slot="09:00", lat=27.18, lng=78.01)
        _simulate_visibility(client, owner_hdr, slot="09:00", visibility_m=120, cell="27.18,78.01")
        _simulate_visibility(client, owner_hdr, slot="09:00", visibility_m=1200, cell="27.25,78.05")

        token = client.post(f"/api/orders/{order['orderId']}/reschedule-link", headers=owner_hdr).json()["token"]

        # Missing coordinates => 400
        no_coords = client.post(
            f"/api/reschedule/{order['orderId']}",
            json={"token": token, "action": "correct_address", "address": "New Street Agra"},
        )
        assert no_coords.status_code == 400

        # Invalid latitude => 400
        bad_lat = client.post(
            f"/api/reschedule/{order['orderId']}",
            json={"token": token, "action": "correct_address", "address": "New Street Agra", "lat": 95, "lng": 78.05},
        )
        assert bad_lat.status_code == 400

        # Valid coordinates in clearer cell => updates address, coords, and recalculates risk
        ok = client.post(
            f"/api/reschedule/{order['orderId']}",
            json={"token": token, "action": "correct_address", "address": "Dayalbagh, Agra", "lat": 27.25, "lng": 78.05},
        )
        assert ok.status_code == 200
        updated = ok.json()["order"]
        assert updated["address"] == "Dayalbagh, Agra"
        assert updated["lat"] == 27.25
        assert updated["lng"] == 78.05
        assert updated["risk"] == "low"
        assert updated["version"] == 2


def test_full_slot_rejected_and_concurrent_bookings_prevent_overbooking(tmp_path: Path) -> None:
    with _make_client(tmp_path, name="concurrency.db") as client:
        owner_hdr = _login_headers(client, "owner-demo", "OwnerTestPassword!1")

        # Fill 12:00 to 7/8 so only 1 spot remains
        for i in range(7):
            _create_order(client, owner_hdr, name=f"Existing {i}", slot="12:00")

        # Create 5 high-risk orders at 09:00 and issue links
        candidates = []
        for i in range(5):
            o = _create_order(client, owner_hdr, name=f"Candidate {i}", slot="09:00")
            candidates.append(o["orderId"])
        _simulate_visibility(client, owner_hdr, slot="09:00", visibility_m=100)

        tokens = {
            oid: client.post(f"/api/orders/{oid}/reschedule-link", headers=owner_hdr).json()["token"]
            for oid in candidates
        }

        def try_reschedule(oid: str) -> int:
            r = client.post(
                f"/api/reschedule/{oid}",
                json={
                    "token": tokens[oid],
                    "action": "reschedule",
                    "newDate": "2026-12-20",
                    "newSlotStart": "12:00",
                },
            )
            return r.status_code

        with ThreadPoolExecutor(max_workers=5) as pool:
            statuses = list(pool.map(try_reschedule, candidates))

        assert sorted(statuses) == [200, 409, 409, 409, 409]
        repo = client.app.state.registry.orders_repo
        assert repo.get_slot("2026-12-20", "12:00")["booked"] == 8
        assert repo.get_slot("2026-12-20", "09:00")["booked"] == 4


def test_migrate_db_script_is_idempotent(tmp_path: Path) -> None:
    db_path = (tmp_path / "migrate_cli.db").as_posix()
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{db_path}", "APP_MODE": "local", "AUTH_MODE": "local"}

    first = subprocess.run(
        [sys.executable, str(ROOT_DIR / "scripts" / "migrate_db.py")],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "2026_12_phase3_reschedule" in first.stdout

    second = subprocess.run(
        [sys.executable, str(ROOT_DIR / "scripts" / "migrate_db.py")],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "already up to date" in second.stdout
