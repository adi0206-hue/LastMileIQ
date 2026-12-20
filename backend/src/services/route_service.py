"""Weather-aware route planning services: LocalHaversineRouteService and AwsLocationRouteService.

LocalHaversineRouteService is the default and requires zero AWS credentials.
AwsLocationRouteService uses Amazon Location Service CalculateRouteMatrix when ROUTE_PROVIDER=aws
and falls back cleanly to Haversine when allowed.
"""
from __future__ import annotations

import logging
from typing import Any

from repositories.interfaces import ForecastRepositoryInterface, OrderRepositoryInterface
from risk_engine import location_cell, slot_hour_key
from route_optimizer import (
    build_haversine_matrix,
    optimize_weather_aware_route,
    validate_coordinates,
)
from services.interfaces import RouteServiceInterface
from validation import InputError, iso_date

LOG = logging.getLogger(__name__)


def _orders_for_route(
    orders: OrderRepositoryInterface, agent_id: str, day: str
) -> tuple[list[dict[str, Any]], int]:
    """Include active unassigned deliveries so owners can plan them before assigning an agent."""
    assigned = orders.list_by_agent(agent_id, day)
    assigned_ids = {item.get("orderId") for item in assigned}
    unassigned = [
        item
        for item in orders.list_by_date(day)
        if not item.get("agentId")
        and item.get("status") in {"pending", "dispatched"}
        and item.get("orderId") not in assigned_ids
    ]
    return assigned + unassigned, len(unassigned)


def _enrich_stops_with_forecasts(
    orders: list[dict[str, Any]],
    forecasts: ForecastRepositoryInterface,
) -> tuple[list[dict[str, Any]], int, list[str]]:
    valid_stops: list[dict[str, Any]] = []
    skipped = 0
    warnings: list[str] = []

    for order in orders:
        if order.get("status") not in {"pending", "dispatched"}:
            continue
        try:
            lat, lng = validate_coordinates(order.get("lat"), order.get("lng"))
        except ValueError as exc:
            skipped += 1
            warnings.append(f"Skipped order {order.get('orderId')} due to invalid coordinates: {exc}")
            continue

        enriched = dict(order)
        enriched["lat"] = lat
        enriched["lng"] = lng
        if enriched.get("visibilityM") is None:
            cell = location_cell(lat, lng)
            hour = slot_hour_key(enriched["date"], enriched["slotStart"])
            effective = forecasts.get_effective(cell, hour)
            if effective is not None:
                enriched["visibilityM"] = effective.get("visibilityM")
                enriched["forecastSource"] = effective.get("source")
        valid_stops.append(enriched)

    return valid_stops, skipped, warnings


class LocalHaversineRouteService(RouteServiceInterface):
    """Default local route optimizer using Haversine straight-line distance + NN + 2-opt."""

    mode_label = "local_haversine"
    is_aws = False

    def __init__(
        self,
        orders: OrderRepositoryInterface,
        forecasts: ForecastRepositoryInterface,
    ) -> None:
        self.orders = orders
        self.forecasts = forecasts

    def plan_route(
        self,
        *,
        day: str,
        agent_id: str,
        agent_username: str,
        depot_lat: float,
        depot_lng: float,
        slot_duration_minutes: int = 120,
        average_speed_kmh: float = 25.0,
        service_minutes_per_stop: int = 6,
    ) -> dict[str, Any]:
        clean_day = iso_date(day)
        try:
            d_lat, d_lng = validate_coordinates(depot_lat, depot_lng)
        except ValueError as exc:
            raise InputError(f"Invalid depot coordinates: {exc}") from exc

        assigned, unassigned_count = _orders_for_route(self.orders, agent_id, clean_day)
        stops, skipped, pre_warnings = _enrich_stops_with_forecasts(assigned, self.forecasts)
        if unassigned_count:
            pre_warnings.insert(
                0,
                f"Route includes {unassigned_count} unassigned active delivery(ies); assign them to an agent after planning."
            )
        points = [(d_lat, d_lng)] + [(s["lat"], s["lng"]) for s in stops]
        matrix = build_haversine_matrix(points) if stops else [[0.0]]

        plan = optimize_weather_aware_route(
            stops=stops,
            depot_lat=d_lat,
            depot_lng=d_lng,
            distance_matrix=matrix,
            slot_duration_minutes=slot_duration_minutes,
            average_speed_kmh=average_speed_kmh,
            service_minutes_per_stop=service_minutes_per_stop,
        )

        return {
            "date": clean_day,
            "agentId": agent_id,
            "agentUsername": agent_username,
            "depot": {"lat": round(d_lat, 6), "lng": round(d_lng, 6)},
            "source": "local_haversine",
            "distanceType": "straight_line_haversine",
            "isAws": False,
            "fallbackUsed": False,
            "fallbackReason": None,
            "etaDisclaimer": (
                "Distances are straight-line Haversine (not actual road travel distance). "
                "Travel times and fog delays are heuristic estimates."
            ),
            "totalStops": plan["totalStops"],
            "skippedInvalidStops": skipped,
            "totalDistanceKm": plan["totalDistanceKm"],
            "estimatedTravelMinutes": plan["estimatedTravelMinutes"],
            "estimatedFogDelayMinutes": plan["estimatedFogDelayMinutes"],
            "estimatedTotalMinutes": plan["estimatedTotalMinutes"],
            "orderedStops": plan["orderedStops"],
            "warnings": pre_warnings + plan["warnings"],
            "algorithm": {
                "construction": "slot_grouped_nearest_neighbour",
                "improvement": "slot_preserving_2_opt",
                "twoOptSwaps": plan["twoOptSwaps"],
                "slotDurationMinutes": slot_duration_minutes,
                "averageSpeedKmh": average_speed_kmh,
            },
        }

    def describe(self) -> dict[str, Any]:
        return {
            "provider": "local",
            "backend": self.mode_label,
            "distanceType": "straight_line_haversine",
            "isAws": False,
        }


MAX_MATRIX_POSITIONS = 10


class AwsLocationRouteService(RouteServiceInterface):
    """Optional Amazon Location Service road-distance matrix adapter with Haversine fallback."""

    mode_label = "aws_location"
    is_aws = True

    def __init__(
        self,
        orders: OrderRepositoryInterface,
        forecasts: ForecastRepositoryInterface,
        *,
        calculator_name: str,
        region_name: str = "ap-south-1",
        timeout_seconds: float = 5.0,
        allow_fallback: bool = True,
        location_client: Any | None = None,
    ) -> None:
        self.orders = orders
        self.forecasts = forecasts
        self.calculator_name = calculator_name
        self.region_name = region_name
        self.timeout_seconds = timeout_seconds
        self.allow_fallback = allow_fallback
        self._client = location_client

    def _get_client(self) -> Any:
        if self._client is None:
            import boto3
            from botocore.config import Config

            cfg = Config(
                region_name=self.region_name,
                connect_timeout=self.timeout_seconds,
                read_timeout=self.timeout_seconds,
                retries={"max_attempts": 1},
            )
            self._client = boto3.client("location", region_name=self.region_name, config=cfg)
        return self._client

    def _fetch_road_matrix(self, points: list[tuple[float, float]]) -> list[list[float]]:
        if not self.calculator_name:
            raise RuntimeError("ROUTE_CALCULATOR_NAME is not configured")
        if len(points) <= 1:
            return [[0.0]]

        # Amazon Location Service uses [lng, lat] order.
        positions = [[lng, lat] for lat, lng in points]
        n = len(points)
        matrix = [[0.0] * n for _ in range(n)]
        # The Esri data source accepts at most 10 departure and 10 destination positions per call.
        for row_start in range(0, n, MAX_MATRIX_POSITIONS):
            departures = positions[row_start:row_start + MAX_MATRIX_POSITIONS]
            for col_start in range(0, n, MAX_MATRIX_POSITIONS):
                destinations = positions[col_start:col_start + MAX_MATRIX_POSITIONS]
                resp = self._get_client().calculate_route_matrix(
                    CalculatorName=self.calculator_name,
                    DeparturePositions=departures,
                    DestinationPositions=destinations,
                    TravelMode="Car",
                    DistanceUnit="Kilometers",
                )
                block = resp.get("RouteMatrix") or []
                if len(block) != len(departures) or any(len(row) != len(destinations) for row in block):
                    raise RuntimeError("Unexpected Amazon Location RouteMatrix dimensions")
                for i, row in enumerate(block, start=row_start):
                    for j, cell in enumerate(row, start=col_start):
                        if i == j:
                            continue
                        if "Error" in cell:
                            raise RuntimeError(f"RouteMatrix cell error: {cell['Error']}")
                        matrix[i][j] = float(cell["Distance"])
        return matrix

    def plan_route(
        self,
        *,
        day: str,
        agent_id: str,
        agent_username: str,
        depot_lat: float,
        depot_lng: float,
        slot_duration_minutes: int = 120,
        average_speed_kmh: float = 25.0,
        service_minutes_per_stop: int = 6,
    ) -> dict[str, Any]:
        clean_day = iso_date(day)
        try:
            d_lat, d_lng = validate_coordinates(depot_lat, depot_lng)
        except ValueError as exc:
            raise InputError(f"Invalid depot coordinates: {exc}") from exc

        assigned, unassigned_count = _orders_for_route(self.orders, agent_id, clean_day)
        stops, skipped, pre_warnings = _enrich_stops_with_forecasts(assigned, self.forecasts)
        if unassigned_count:
            pre_warnings.insert(
                0,
                f"Route includes {unassigned_count} unassigned active delivery(ies); assign them to an agent after planning."
            )
        points = [(d_lat, d_lng)] + [(s["lat"], s["lng"]) for s in stops]

        fallback_used = False
        fallback_reason: str | None = None
        source = "aws_location"
        distance_type = "road_network_matrix"
        is_aws = True

        if not stops:
            matrix = [[0.0]]
        else:
            try:
                matrix = self._fetch_road_matrix(points)
            except Exception as exc:
                reason = f"{type(exc).__name__}: {exc}"
                LOG.warning("aws_location_route_failed fallback=%s reason=%s", self.allow_fallback, reason)
                if not self.allow_fallback:
                    raise RuntimeError(f"Amazon Location Service route matrix failed: {reason}") from exc
                matrix = build_haversine_matrix(points)
                fallback_used = True
                fallback_reason = reason
                source = "local_haversine_fallback"
                distance_type = "straight_line_haversine"
                is_aws = False

        plan = optimize_weather_aware_route(
            stops=stops,
            depot_lat=d_lat,
            depot_lng=d_lng,
            distance_matrix=matrix,
            slot_duration_minutes=slot_duration_minutes,
            average_speed_kmh=average_speed_kmh,
            service_minutes_per_stop=service_minutes_per_stop,
        )

        eta_disclaimer = (
            "Road distances come from Amazon Location Service; fog delay penalties remain heuristic estimates."
            if is_aws
            else "Fallback active: distances are straight-line Haversine (not actual road travel distance). "
            "Travel times and fog delays are heuristic estimates."
        )

        return {
            "date": clean_day,
            "agentId": agent_id,
            "agentUsername": agent_username,
            "depot": {"lat": round(d_lat, 6), "lng": round(d_lng, 6)},
            "source": source,
            "distanceType": distance_type,
            "isAws": is_aws,
            "fallbackUsed": fallback_used,
            "fallbackReason": fallback_reason,
            "etaDisclaimer": eta_disclaimer,
            "totalStops": plan["totalStops"],
            "skippedInvalidStops": skipped,
            "totalDistanceKm": plan["totalDistanceKm"],
            "estimatedTravelMinutes": plan["estimatedTravelMinutes"],
            "estimatedFogDelayMinutes": plan["estimatedFogDelayMinutes"],
            "estimatedTotalMinutes": plan["estimatedTotalMinutes"],
            "orderedStops": plan["orderedStops"],
            "warnings": pre_warnings + plan["warnings"],
            "algorithm": {
                "construction": "slot_grouped_nearest_neighbour",
                "improvement": "slot_preserving_2_opt",
                "twoOptSwaps": plan["twoOptSwaps"],
                "slotDurationMinutes": slot_duration_minutes,
                "averageSpeedKmh": average_speed_kmh,
            },
        }

    def describe(self) -> dict[str, Any]:
        return {
            "provider": "aws",
            "backend": self.mode_label,
            "calculatorName": self.calculator_name or None,
            "distanceType": "road_network_matrix",
            "isAws": True,
            "allowFallback": self.allow_fallback,
        }
