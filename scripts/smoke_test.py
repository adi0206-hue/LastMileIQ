"""End-to-end LastMileIQ smoke check using a clean temporary SQLite database."""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND_SRC = ROOT / "backend" / "src"
sys.path.insert(0, str(BACKEND_SRC))

from app import create_app  # noqa: E402
from config import Settings  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


DAY = "2026-12-20"
SLOTS = ("09:00", "12:00", "15:00")


class FakeWeatherResponse:
    def raise_for_status(self) -> None:
        return None

    @staticmethod
    def json() -> dict:
        return {
            "hourly": {
                "time": [f"{DAY}T09:00", f"{DAY}T12:00", f"{DAY}T15:00", f"{DAY}T18:00"],
                "visibility": [1200, 350, 800, 1500],
            }
        }


class FakeWeatherClient:
    """Return a predictable Open-Meteo shaped payload without using the network."""

    def get(self, url: str, *, params: dict, timeout: float) -> FakeWeatherResponse:
        assert "latitude" in params and "longitude" in params
        assert params.get("hourly") == "visibility"
        assert params.get("timezone") == "Asia/Kolkata"
        assert timeout > 0
        return FakeWeatherResponse()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print(f"PASS  {message}")


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="lastmileiq-smoke-") as temp_dir:
        database = (Path(temp_dir) / "smoke.db").as_posix()
        settings = Settings(
            app_mode="local",
            database_url=f"sqlite:///{database}",
            auth_mode="local",
            auth_secret="smoke-test-only-secret",
            seed_demo_users=True,
            demo_owner_password="SmokeOwner!2026",
            demo_agent_password="SmokeAgent!2026",
            enable_weather_scheduler=False,
            enable_notification_worker=False,
            weather_provider="open_meteo",
            route_provider="local",
            risk_provider="local",
        )

        with TestClient(create_app(settings)) as client:
            database_engine = client.app.state.registry.orders_repo.session_factory.kw["bind"]
            client.app.state.registry.weather._http_client = FakeWeatherClient()

            health = client.get("/api/health")
            require(health.status_code == 200 and health.json()["status"] == "ok", "API health is OK")

            login = client.post(
                "/api/auth/login",
                json={"username": "owner-demo", "password": "SmokeOwner!2026"},
            )
            require(login.status_code == 200, "fresh database owner login succeeds")
            headers = {"Authorization": f"Bearer {login.json()['token']}"}

            created_orders = []
            for index, slot in enumerate(SLOTS):
                created = client.post(
                    "/api/orders",
                    headers=headers,
                    json={
                        "name": f"Smoke Delivery {index + 1}",
                        "contact": f"98765432{index:02d}",
                        "address": f"Test Street {index + 1}, Agra",
                        "lat": 27.181 + index * 0.001,
                        "lng": 78.011 + index * 0.001,
                        "date": DAY,
                        "slotStart": slot,
                    },
                )
                require(created.status_code == 201, f"delivery creation for {slot} succeeds")
                created_orders.append(created.json())

            orders_before_weather = client.get(f"/api/orders?date={DAY}", headers=headers)
            counts = orders_before_weather.json()["counts"]
            require(counts["total"] == 3 and counts["unknownRisk"] == 3, "initial delivery and risk statistics are correct")

            refreshed = client.post(f"/api/weather/refresh?date={DAY}", headers=headers)
            require(refreshed.status_code == 200, "Open-Meteo refresh endpoint succeeds")
            refresh_summary = refreshed.json()
            require(
                refresh_summary["checkedCells"] == 1
                and refresh_summary["updatedOrders"] == 3
                and not refresh_summary["failedCells"],
                "forecast refresh reads one location cell and updates all three deliveries",
            )

            weather = client.get(f"/api/weather?date={DAY}", headers=headers)
            forecasts = weather.json()["forecasts"]
            require(weather.status_code == 200 and any(item["source"] == "live" for item in forecasts), "live forecast records are available")

            live_orders = client.get(f"/api/orders?date={DAY}", headers=headers).json()
            live_counts = live_orders["counts"]
            require(
                (live_counts["highRisk"], live_counts["mediumRisk"], live_counts["lowRisk"])
                == (0, 1, 2),
                "weather risk statistics match 1200m low, 350m medium, and 800m low visibility",
            )

            route_payload = {"date": DAY, "agentUsername": "agent-demo"}
            route = client.post("/api/routes/plan", headers=headers, json=route_payload)
            require(route.status_code == 200, "route planning endpoint succeeds")
            live_route = route.json()
            require(live_route["totalStops"] == 3, "route includes all three active deliveries, including unassigned orders")
            require(
                [stop["slotStart"] for stop in live_route["orderedStops"]] == list(SLOTS),
                "optimized route preserves scheduled slot order",
            )
            require(live_route["totalDistanceKm"] > 0, "route distance is calculated")
            require(live_route["estimatedFogDelayMinutes"] == 7, "live route fog delay matches the moderate fog stop")

            fog = client.post(
                "/api/simulate",
                headers=headers,
                json={
                    "locationCell": "27.18,78.01",
                    "date": DAY,
                    "slotStart": "09:00",
                    "visibilityM": 150,
                },
            )
            require(fog.status_code == 200 and fog.json()["updatedOrders"] == 1, "dense-fog simulation updates the matching delivery")

            fog_orders = client.get(f"/api/orders?date={DAY}", headers=headers).json()
            fog_order = next(item for item in fog_orders["items"] if item["orderId"] == created_orders[0]["orderId"])
            require(
                fog_order["risk"] == "high"
                and fog_order["riskScore"] == 70
                and fog_order["visibilityM"] == 150
                and fog_order["forecastSource"] == "simulated",
                "150m simulated visibility produces the expected high risk score and source",
            )
            require(fog_orders["counts"]["highRisk"] == 1, "high-risk dashboard count updates after fog simulation")

            fog_route = client.post("/api/routes/plan", headers=headers, json=route_payload).json()
            first_stop = next(stop for stop in fog_route["orderedStops"] if stop["slotStart"] == "09:00")
            require(
                first_stop["risk"] == "high"
                and first_stop["visibilityM"] == 150
                and first_stop["estimatedFogDelayMinutes"] == 15,
                "route prediction shows the fog stop and 15-minute estimated delay",
            )
            require(fog_route["estimatedFogDelayMinutes"] == 22, "total route fog delay increases from 7 to 22 minutes")

            cleared = client.post(
                "/api/simulate",
                headers=headers,
                json={
                    "locationCell": "27.18,78.01",
                    "date": DAY,
                    "slotStart": "09:00",
                    "clear": True,
                },
            )
            require(cleared.status_code == 200 and cleared.json()["updatedOrders"] == 1, "fog override reset succeeds")

            reset_orders = client.get(f"/api/orders?date={DAY}", headers=headers).json()
            reset_first = next(item for item in reset_orders["items"] if item["orderId"] == created_orders[0]["orderId"])
            reset_route = client.post("/api/routes/plan", headers=headers, json=route_payload).json()
            require(
                reset_first["risk"] == "low"
                and reset_first["riskScore"] == 10
                and reset_first["visibilityM"] == 1200,
                "clearing simulation restores the live forecast risk",
            )
            require(reset_route["estimatedFogDelayMinutes"] == 7, "route delay returns to the live-weather estimate")

        database_engine.dispose()

    print("\nSmoke check passed. Existing project database was not modified.")


if __name__ == "__main__":
    main()
