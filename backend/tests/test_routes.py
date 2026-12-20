"""Unit and API tests for Phase 6 weather-aware route optimization."""
from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "backend" / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from app import create_app
from config import Settings
from route_optimizer import (
    build_haversine_matrix,
    fog_delay_estimate_minutes,
    haversine_km,
    nearest_neighbour_slot,
    two_opt_slot,
    validate_coordinates,
)
from services.route_service import AwsLocationRouteService


def _make_client(tmp_path: Path, name: str = "phase6.db", **overrides) -> TestClient:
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
        **overrides,
    )
    return TestClient(create_app(settings))


def _login_headers(client: TestClient, username: str, password: str) -> dict[str, str]:
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['token']}"}


def _create_and_assign(
    client: TestClient,
    owner_hdr: dict[str, str],
    *,
    name: str,
    lat: float,
    lng: float,
    slot: str = "09:00",
    day: str = "2026-12-20",
    agent_username: str = "agent-demo",
) -> dict:
    created = client.post(
        "/api/orders",
        json={
            "name": name,
            "contact": "9876543210",
            "address": f"{name}, Agra",
            "lat": lat,
            "lng": lng,
            "date": day,
            "slotStart": slot,
            "sample": True,
        },
        headers=owner_hdr,
    )
    assert created.status_code == 201, created.text
    order = created.json()
    assigned = client.post(
        f"/api/orders/{order['orderId']}/assign",
        json={"agentUsername": agent_username},
        headers=owner_hdr,
    )
    assert assigned.status_code == 200, assigned.text
    return assigned.json()


def test_haversine_duplicate_coords_and_validation() -> None:
    assert haversine_km(27.1767, 78.0081, 27.1767, 78.0081) == 0.0
    # ~1 degree of latitude is ~111.19 km
    dist = haversine_km(27.0, 78.0, 28.0, 78.0)
    assert 110.5 <= dist <= 111.5

    assert validate_coordinates(27.18, 78.01) == (27.18, 78.01)
    for bad_lat, bad_lng in [(91, 78), (-91, 78), (27, 181), (math.nan, 78), (True, 78), ("abc", 78)]:
        with pytest.raises(ValueError):
            validate_coordinates(bad_lat, bad_lng)

    assert fog_delay_estimate_minutes(None) == 0
    assert fog_delay_estimate_minutes(199) == 15
    assert fog_delay_estimate_minutes(200) == 7
    assert fog_delay_estimate_minutes(500) == 7
    assert fog_delay_estimate_minutes(501) == 0


def test_two_opt_improves_nearest_neighbour_route_distance() -> None:
    # Construct points where greedy nearest neighbour creates a suboptimal path that 2-opt improves:
    # Depot at (0, 0). Stops: A=(0, 1), B=(0, 3), C=(0, 2) -> Wait: in 1D/2D crossing:
    # Depot=(0,0), S1=(0.0, 0.01), S2=(0.05, 0.01), S3=(0.0, 0.05), S4=(0.05, 0.05)
    # Force an initial crossed order [1, 4, 2, 3] and verify 2-opt uncrosses to shorter path.
    points = [
        (27.17, 78.00),  # 0: depot
        (27.17, 78.01),  # 1: SW
        (27.22, 78.01),  # 2: NW
        (27.17, 78.06),  # 3: SE
        (27.22, 78.06),  # 4: NE
    ]
    matrix = build_haversine_matrix(points)
    crossed = [1, 4, 2, 3]
    crossed_cost = matrix[0][1] + matrix[1][4] + matrix[4][2] + matrix[2][3]
    improved, swaps = two_opt_slot(0, crossed, matrix)
    improved_cost = (
        matrix[0][improved[0]]
        + matrix[improved[0]][improved[1]]
        + matrix[improved[1]][improved[2]]
        + matrix[improved[2]][improved[3]]
    )
    assert swaps >= 1
    assert improved_cost < crossed_cost

    # Also test Nearest Neighbour construction from depot
    nn = nearest_neighbour_slot(0, [1, 2, 3, 4], matrix, {1: "1", 2: "2", 3: "3", 4: "4"})
    assert nn[0] == 1  # Closest stop to depot is SW


def test_route_plan_auth_empty_single_duplicate_and_invalid_depot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "boto3", None)
    with _make_client(tmp_path, name="route_basics.db", route_provider="local") as client:
        owner_hdr = _login_headers(client, "owner-demo", "OwnerTestPassword!1")
        agent_hdr = _login_headers(client, "agent-demo", "AgentTestPassword!1")

        # Unauthenticated & agent forbidden
        assert client.post("/api/routes/plan", json={"date": "2026-12-20", "agentUsername": "agent-demo"}).status_code == 401
        assert (
            client.post(
                "/api/routes/plan",
                json={"date": "2026-12-20", "agentUsername": "agent-demo"},
                headers=agent_hdr,
            ).status_code
            == 403
        )

        # Invalid depot coordinates => 400
        bad_depot = client.post(
            "/api/routes/plan",
            json={"date": "2026-12-20", "agentUsername": "agent-demo", "depotLat": 120.0, "depotLng": 78.01},
            headers=owner_hdr,
        )
        assert bad_depot.status_code == 400

        # Empty route => 200 with 0 stops & clear warning
        empty = client.post(
            "/api/routes/plan",
            json={"date": "2026-12-20", "agentUsername": "agent-demo"},
            headers=owner_hdr,
        )
        assert empty.status_code == 200
        e_body = empty.json()
        assert e_body["totalStops"] == 0
        assert e_body["totalDistanceKm"] == 0.0
        assert e_body["source"] == "local_haversine"
        assert e_body["distanceType"] == "straight_line_haversine"
        assert e_body["isAws"] is False
        assert "No active assigned deliveries" in e_body["warnings"][0]

        # Single-stop route + duplicate coordinate stop
        _create_and_assign(client, owner_hdr, name="Stop One", lat=27.18, lng=78.02, slot="09:00")
        single = client.post(
            "/api/routes/plan",
            json={"date": "2026-12-20", "agentUsername": "agent-demo"},
            headers=owner_hdr,
        )
        assert single.status_code == 200
        assert single.json()["totalStops"] == 1
        assert single.json()["orderedStops"][0]["legDistanceKm"] > 0

        _create_and_assign(client, owner_hdr, name="Stop Duplicate", lat=27.18, lng=78.02, slot="09:00")
        dup = client.post(
            "/api/routes/plan",
            json={"date": "2026-12-20", "agentUsername": "agent-demo"},
            headers=owner_hdr,
        )
        assert dup.status_code == 200
        assert dup.json()["orderedStops"][1]["legDistanceKm"] == 0.0


def test_slot_preservation_fog_delay_late_warnings_and_reschedule_refresh(tmp_path: Path) -> None:
    with _make_client(tmp_path, name="route_fog_reschedule.db") as client:
        owner_hdr = _login_headers(client, "owner-demo", "OwnerTestPassword!1")

        # Create 3 orders at 09:00 and 1 at 12:00 (even if 12:00 is closer to depot, 09:00 must come first!)
        o_12 = _create_and_assign(client, owner_hdr, name="Noon Close", lat=27.1768, lng=78.0082, slot="12:00")
        o_09_a = _create_and_assign(client, owner_hdr, name="Morning A", lat=27.20, lng=78.03, slot="09:00")
        o_09_b = _create_and_assign(client, owner_hdr, name="Morning B", lat=27.22, lng=78.05, slot="09:00")
        o_09_c = _create_and_assign(client, owner_hdr, name="Morning C", lat=27.24, lng=78.07, slot="09:00")

        # Simulate severe fog (<200m => +15 min/stop) on 09:00 across cells and clear on 12:00
        for cell in ["27.20,78.03", "27.22,78.05", "27.24,78.07"]:
            client.post(
                "/api/simulate",
                json={"locationCell": cell, "date": "2026-12-20", "slotStart": "09:00", "visibilityM": 120},
                headers=owner_hdr,
            )
        client.post(
            "/api/simulate",
            json={"locationCell": "27.18,78.01", "date": "2026-12-20", "slotStart": "12:00", "visibilityM": 1500},
            headers=owner_hdr,
        )

        # Narrow slotDurationMinutes=30 ensures 3 fog-delayed morning stops trigger lateRiskWarning
        plan1 = client.post(
            "/api/routes/plan",
            json={"date": "2026-12-20", "agentUsername": "agent-demo", "slotDurationMinutes": 30},
            headers=owner_hdr,
        ).json()

        # Chronological slot priority preserved: all 09:00 stops before 12:00 stop
        slots_order = [s["slotStart"] for s in plan1["orderedStops"]]
        assert slots_order == ["09:00", "09:00", "09:00", "12:00"]
        assert plan1["orderedStops"][0]["estimatedFogDelayMinutes"] == 15
        assert plan1["estimatedFogDelayMinutes"] == 45
        assert any(s["lateRiskWarning"] is not None for s in plan1["orderedStops"])
        assert any("exceeds slot window" in w for w in plan1["warnings"])

        # Customer reschedules Morning C from 09:00 to 12:00 -> route refresh immediately moves it into 12:00 group
        link = client.post(f"/api/orders/{o_09_c['orderId']}/reschedule-link", headers=owner_hdr).json()
        client.post(
            f"/api/reschedule/{o_09_c['orderId']}",
            json={"token": link["token"], "action": "reschedule", "newDate": "2026-12-20", "newSlotStart": "12:00"},
        )

        plan2 = client.post(
            "/api/routes/plan",
            json={"date": "2026-12-20", "agentUsername": "agent-demo", "slotDurationMinutes": 30},
            headers=owner_hdr,
        ).json()
        assert [s["slotStart"] for s in plan2["orderedStops"]] == ["09:00", "09:00", "12:00", "12:00"]
        assert plan2["estimatedFogDelayMinutes"] == 30  # One fewer stop in 09:00 fog


def test_aws_location_adapter_and_explicit_haversine_fallback(tmp_path: Path) -> None:
    with _make_client(tmp_path, name="route_aws.db") as client:
        owner_hdr = _login_headers(client, "owner-demo", "OwnerTestPassword!1")
        agent = _create_and_assign(client, owner_hdr, name="Loc Stop 1", lat=27.18, lng=78.02, slot="09:00")
        _create_and_assign(client, owner_hdr, name="Loc Stop 2", lat=27.20, lng=78.04, slot="09:00")

        registry = client.app.state.registry

        class MockLocationClient:
            def calculate_route_matrix(self, **_kwargs):
                # 3x3 road matrix (depot, stop1, stop2)
                return {
                    "RouteMatrix": [
                        [{"Distance": 0.0}, {"Distance": 3.5}, {"Distance": 8.0}],
                        [{"Distance": 3.5}, {"Distance": 0.0}, {"Distance": 4.2}],
                        [{"Distance": 8.0}, {"Distance": 4.2}, {"Distance": 0.0}],
                    ]
                }

        aws_routes = AwsLocationRouteService(
            orders=registry.orders_repo,
            forecasts=registry.forecasts_repo,
            calculator_name="LastMileIQCalculator",
            location_client=MockLocationClient(),
        )
        ok_plan = aws_routes.plan_route(
            day="2026-12-20",
            agent_id=agent["agentId"],
            agent_username="agent-demo",
            depot_lat=27.1767,
            depot_lng=78.0081,
        )
        assert ok_plan["source"] == "aws_location"
        assert ok_plan["distanceType"] == "road_network_matrix"
        assert ok_plan["isAws"] is True
        assert ok_plan["fallbackUsed"] is False
        assert ok_plan["totalDistanceKm"] == 7.7

        class FailingLocationClient:
            def calculate_route_matrix(self, **_kwargs):
                raise TimeoutError("Location Service timed out")

        fallback_routes = AwsLocationRouteService(
            orders=registry.orders_repo,
            forecasts=registry.forecasts_repo,
            calculator_name="LastMileIQCalculator",
            allow_fallback=True,
            location_client=FailingLocationClient(),
        )
        fb_plan = fallback_routes.plan_route(
            day="2026-12-20",
            agent_id=agent["agentId"],
            agent_username="agent-demo",
            depot_lat=27.1767,
            depot_lng=78.0081,
        )
        assert fb_plan["source"] == "local_haversine_fallback"
        assert fb_plan["distanceType"] == "straight_line_haversine"
        assert fb_plan["isAws"] is False
        assert fb_plan["fallbackUsed"] is True
        assert "TimeoutError" in fb_plan["fallbackReason"]


def test_aws_location_matrix_is_split_into_blocks_of_ten() -> None:
    from services.route_service import AwsLocationRouteService

    calls = []

    class FakeLocation:
        def calculate_route_matrix(self, **kwargs):
            dep, dest = kwargs["DeparturePositions"], kwargs["DestinationPositions"]
            assert len(dep) <= 10 and len(dest) <= 10
            calls.append((len(dep), len(dest)))
            return {"RouteMatrix": [[{"Distance": d[0] * 100 + e[0]} for e in dest] for d in dep]}

    service = AwsLocationRouteService(None, None, calculator_name="c", location_client=FakeLocation())
    matrix = service._fetch_road_matrix([(0.0, float(i)) for i in range(16)])

    assert sorted(calls) == [(6, 6), (6, 10), (10, 6), (10, 10)]
    assert all(matrix[i][j] == (0.0 if i == j else i * 100 + j) for i in range(16) for j in range(16))
