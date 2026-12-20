"""Open-Meteo weather fetching, SQLite forecast caching, simulation, and risk recalculation."""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from repositories.interfaces import ForecastRepositoryInterface, OrderRepositoryInterface
from risk_engine import location_cell, parse_location_cell, slot_hour_key
from services.interfaces import NotificationServiceInterface, RiskServiceInterface
from validation import InputError, iso_date

LOG = logging.getLogger(__name__)


class WeatherService:
    """Fetches hourly visibility from Open-Meteo and triggers deterministic risk scoring."""

    def __init__(
        self,
        forecasts: ForecastRepositoryInterface,
        orders: OrderRepositoryInterface,
        risk: RiskServiceInterface,
        notifications: NotificationServiceInterface | None = None,
        open_meteo_url: str = "https://api.open-meteo.com/v1/forecast",
        timeout_seconds: float = 8.0,
        forecast_ttl_seconds: int = 3600,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.forecasts = forecasts
        self.orders = orders
        self.risk = risk
        self.notifications = notifications
        self.open_meteo_url = open_meteo_url
        self.timeout_seconds = timeout_seconds
        self.forecast_ttl_seconds = forecast_ttl_seconds
        self._http_client = http_client

    def fetch_open_meteo_cell(self, lat: float, lng: float) -> dict[str, float]:
        """Fetch hourly visibility (meters) in Asia/Kolkata from Open-Meteo for one cell."""
        params = {
            "latitude": round(float(lat), 2),
            "longitude": round(float(lng), 2),
            "hourly": "visibility",
            "timezone": "Asia/Kolkata",
            "forecast_days": 3,
        }
        if self._http_client is not None:
            response = self._http_client.get(self.open_meteo_url, params=params, timeout=self.timeout_seconds)
        else:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                response = client.get(self.open_meteo_url, params=params)
        response.raise_for_status()
        payload = response.json()

        hourly = payload.get("hourly") or {}
        times = hourly.get("time") or []
        visibilities = hourly.get("visibility") or []
        if not isinstance(times, list) or not isinstance(visibilities, list) or len(times) != len(visibilities):
            raise ValueError("Invalid Open-Meteo hourly visibility payload")

        parsed: dict[str, float] = {}
        for hour_key, vis_value in zip(times, visibilities):
            if isinstance(hour_key, str) and vis_value is not None:
                parsed[hour_key] = float(vis_value)
        if not parsed:
            raise ValueError("Open-Meteo returned no hourly visibility points")
        return parsed

    def recalculate_orders(self, orders: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Score a list of orders against resolved forecasts and persist updated risk fields."""
        if not orders:
            _, execution = self.risk.score_many([])
            return [], execution

        items_to_score: list[dict[str, Any]] = []
        for order in orders:
            cell = location_cell(order["lat"], order["lng"])
            hour = slot_hour_key(order["date"], order["slotStart"])
            forecast = self.forecasts.get_effective(cell, hour)
            items_to_score.append({"order": order, "forecast": forecast})

        scored_results, execution = self.risk.score_many(items_to_score)
        execution_mode = execution.get("executedOn", "local")
        updated_orders: list[dict[str, Any]] = []
        for order, scored in zip(orders, scored_results):
            updated = self.orders.update_risk(order["orderId"], scored, execution_mode)
            if updated is not None:
                updated_orders.append(updated)
                if updated.get("risk") == "high" and self.notifications is not None:
                    dedupe = (
                        f"high_risk:{updated['orderId']}:{updated['date']}:{updated['slotStart']}:"
                        f"{updated.get('riskScore')}:{updated.get('forecastSource') or 'none'}"
                    )
                    self.notifications.notify(
                        "high_risk_detected",
                        {
                            "orderId": updated["orderId"],
                            "date": updated["date"],
                            "slotStart": updated["slotStart"],
                            "risk": updated["risk"],
                            "riskScore": updated.get("riskScore"),
                            "status": updated.get("status"),
                        },
                        dedupe_key=dedupe,
                    )
        return updated_orders, execution

    def refresh_for_pending_orders(self, day: str | None = None) -> dict[str, Any]:
        """Refresh Open-Meteo forecasts for pending orders; preserve last forecast on failure."""
        if day is not None:
            day = iso_date(day)
        pending = self.orders.list_pending(day)
        cells: dict[str, tuple[float, float]] = {}
        for order in pending:
            cell = location_cell(order["lat"], order["lng"])
            if cell not in cells:
                cells[cell] = (round(float(order["lat"]), 2), round(float(order["lng"]), 2))

        now_dt = datetime.now(timezone.utc)
        fetched_at = now_dt.isoformat()
        ttl = int(now_dt.timestamp()) + self.forecast_ttl_seconds

        refreshed_cells: list[str] = []
        failed_cells: list[dict[str, str]] = []
        hours_stored = 0

        for cell, (cell_lat, cell_lng) in cells.items():
            try:
                hourly = self.fetch_open_meteo_cell(cell_lat, cell_lng)
                hours_stored += self.forecasts.upsert_live_batch(
                    location_cell=cell,
                    hourly_visibility=hourly,
                    fetched_at=fetched_at,
                    ttl=ttl,
                )
                refreshed_cells.append(cell)
            except Exception as exc:
                # Preserve last available forecast in SQLite rather than clearing cached rows.
                LOG.warning("open_meteo_fetch_failed cell=%s err=%s", cell, type(exc).__name__)
                failed_cells.append({"locationCell": cell, "error": f"{type(exc).__name__}: {exc}"})

        updated_orders, execution = self.recalculate_orders(pending)
        return {
            "checkedCells": len(cells),
            "refreshedCells": refreshed_cells,
            "failedCells": failed_cells,
            "preservedFallbackUsed": bool(failed_cells),
            "hoursStored": hours_stored,
            "updatedOrders": len(updated_orders),
            "riskExecution": execution,
            "checkedAt": fetched_at,
        }

    def simulate_weather(
        self,
        *,
        location_cell_value: str | None = None,
        lat: float | None = None,
        lng: float | None = None,
        hour: str | None = None,
        date: str | None = None,
        slot_start: str | None = None,
        visibility_m: float | None = None,
        clear: bool = False,
    ) -> dict[str, Any]:
        """Set or clear a simulated fog visibility override and recalculate affected orders."""
        if location_cell_value:
            try:
                parsed_lat, parsed_lng = parse_location_cell(location_cell_value)
            except ValueError as exc:
                raise InputError(str(exc)) from exc
            cell = location_cell(parsed_lat, parsed_lng)
        elif lat is not None and lng is not None:
            if not (-90.0 <= float(lat) <= 90.0 and -180.0 <= float(lng) <= 180.0):
                raise InputError("lat/lng out of bounds")
            cell = location_cell(float(lat), float(lng))
        else:
            raise InputError("Provide locationCell or lat and lng")

        if hour:
            if len(hour) != 16 or "T" not in hour:
                raise InputError("hour must be YYYY-MM-DDTHH:00")
            day_part, time_part = hour.split("T", 1)
            try:
                resolved_hour = slot_hour_key(day_part, time_part)
            except ValueError as exc:
                raise InputError(str(exc)) from exc
        elif date and slot_start:
            try:
                resolved_hour = slot_hour_key(date, slot_start)
            except ValueError as exc:
                raise InputError(str(exc)) from exc
        else:
            raise InputError("Provide hour (YYYY-MM-DDTHH:00) or date and slotStart")

        if not clear:
            if visibility_m is None:
                raise InputError("visibilityM is required when clear is false")
            vis = float(visibility_m)
            if vis < 0 or vis > 50000:
                raise InputError("visibilityM must be between 0 and 50000")
            now_iso = datetime.now(timezone.utc).isoformat()
            forecast = self.forecasts.set_simulation(cell, resolved_hour, vis, now_iso)
        else:
            forecast = self.forecasts.clear_simulation(cell, resolved_hour)

        target_day = resolved_hour[:10]
        matching_orders = [
            order
            for order in self.orders.list_pending(target_day)
            if location_cell(order["lat"], order["lng"]) == cell
            and slot_hour_key(order["date"], order["slotStart"]) == resolved_hour
        ]
        updated_orders, execution = self.recalculate_orders(matching_orders)
        return {
            "locationCell": cell,
            "hour": resolved_hour,
            "clear": clear,
            "forecast": forecast,
            "updatedOrders": len(updated_orders),
            "items": updated_orders,
            "riskExecution": execution,
        }

    def list_weather(
        self,
        day: str | None = None,
        location_cell_value: str | None = None,
        refresh: bool = False,
    ) -> dict[str, Any]:
        """Return stored forecasts (optionally refreshing from Open-Meteo first)."""
        if day is not None:
            day = iso_date(day)
        if location_cell_value is not None:
            try:
                parsed_lat, parsed_lng = parse_location_cell(location_cell_value)
                location_cell_value = location_cell(parsed_lat, parsed_lng)
            except ValueError as exc:
                raise InputError(str(exc)) from exc

        refresh_summary = self.refresh_for_pending_orders(day) if refresh else None
        forecasts = self.forecasts.list_forecasts(date_prefix=day, location_cell=location_cell_value)
        return {
            "forecasts": forecasts,
            "count": len(forecasts),
            "refresh": refresh_summary,
            "riskProvider": self.risk.describe(),
        }
