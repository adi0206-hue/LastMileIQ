"""Pure-Python weather-aware delivery route optimizer.

Implements:
- Haversine straight-line distance (clearly distinguished from road distance)
- Slot-grouped Nearest Neighbour construction
- Slot-preserving 2-opt local search improvement
- Heuristic fog delay penalties and late-delivery warnings
"""
from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

EARTH_RADIUS_KM = 6371.0088


def validate_coordinates(lat: Any, lng: Any) -> tuple[float, float]:
    """Validate geographic coordinates, rejecting booleans, NaN, Inf, and out-of-bounds values."""
    if isinstance(lat, bool) or isinstance(lng, bool):
        raise ValueError("Coordinates must be numeric, not boolean")
    try:
        lat_f = float(lat)
        lng_f = float(lng)
    except (TypeError, ValueError) as exc:
        raise ValueError("Coordinates must be valid decimal numbers") from exc

    if not (math.isfinite(lat_f) and math.isfinite(lng_f)):
        raise ValueError("Coordinates must be finite numbers")
    if not (-90.0 <= lat_f <= 90.0 and -180.0 <= lng_f <= 180.0):
        raise ValueError("Coordinates out of bounds (lat: -90..90, lng: -180..180)")
    return lat_f, lng_f


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Compute great-circle (straight-line) distance in kilometers between two coordinates."""
    if lat1 == lat2 and lng1 == lng2:
        return 0.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)

    sin_half_phi = math.sin(d_phi / 2.0)
    sin_half_lam = math.sin(d_lambda / 2.0)
    a = sin_half_phi * sin_half_phi + math.cos(phi1) * math.cos(phi2) * sin_half_lam * sin_half_lam
    a = min(1.0, max(0.0, a))
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return EARTH_RADIUS_KM * c


def build_haversine_matrix(points: list[tuple[float, float]]) -> list[list[float]]:
    """Build an NxN symmetric Haversine straight-line distance matrix in km."""
    n = len(points)
    matrix = [[0.0] * n for _ in range(n)]
    for i in range(n):
        lat_i, lng_i = points[i]
        for j in range(i + 1, n):
            dist = haversine_km(lat_i, lng_i, points[j][0], points[j][1])
            matrix[i][j] = dist
            matrix[j][i] = dist
    return matrix


def fog_delay_estimate_minutes(visibility_m: float | None) -> int:
    """Heuristic fog delay estimate in minutes per stop (clearly labelled as an estimate)."""
    if visibility_m is None:
        return 0
    if visibility_m < 200:
        return 15
    if visibility_m <= 500:
        return 7
    return 0


def _slot_to_minutes(slot_start: str) -> int:
    hh, mm = slot_start.split(":", 1)
    return int(hh) * 60 + int(mm)


def _minutes_to_hhmm(total_minutes: float) -> str:
    rounded = int(round(total_minutes))
    day_offset, rem = divmod(rounded, 1440)
    hh, mm = divmod(rem, 60)
    suffix = f" (+{day_offset}d)" if day_offset > 0 else ""
    return f"{hh:02d}:{mm:02d}{suffix}"


def _open_path_distance(anchor_idx: int, route: list[int], matrix: list[list[float]]) -> float:
    if not route:
        return 0.0
    total = matrix[anchor_idx][route[0]]
    for k in range(len(route) - 1):
        total += matrix[route[k]][route[k + 1]]
    return total


def nearest_neighbour_slot(
    anchor_idx: int,
    candidate_indices: list[int],
    matrix: list[list[float]],
    tie_breakers: dict[int, str],
) -> list[int]:
    """Construct an initial open tour for one slot group using Nearest Neighbour."""
    remaining = list(candidate_indices)
    ordered: list[int] = []
    current = anchor_idx
    while remaining:
        next_idx = min(remaining, key=lambda idx: (matrix[current][idx], tie_breakers[idx]))
        ordered.append(next_idx)
        remaining.remove(next_idx)
        current = next_idx
    return ordered


def two_opt_slot(
    anchor_idx: int,
    route: list[int],
    matrix: list[list[float]],
    *,
    max_passes: int = 50,
    epsilon: float = 1e-6,
) -> tuple[list[int], int]:
    """Improve an open tour within a single slot group using 2-opt segment reversals."""
    n = len(route)
    if n < 2:
        return list(route), 0

    best = list(route)
    best_cost = _open_path_distance(anchor_idx, best, matrix)
    swaps = 0

    for _ in range(max_passes):
        improved = False
        for i in range(n - 1):
            for j in range(i + 1, n):
                candidate = best[:i] + list(reversed(best[i : j + 1])) + best[j + 1 :]
                cand_cost = _open_path_distance(anchor_idx, candidate, matrix)
                if cand_cost + epsilon < best_cost:
                    best = candidate
                    best_cost = cand_cost
                    swaps += 1
                    improved = True
                    break
            if improved:
                break
        if not improved:
            break
    return best, swaps


def optimize_weather_aware_route(
    *,
    stops: list[dict[str, Any]],
    depot_lat: float,
    depot_lng: float,
    distance_matrix: list[list[float]],
    slot_duration_minutes: int = 120,
    average_speed_kmh: float = 25.0,
    service_minutes_per_stop: int = 6,
) -> dict[str, Any]:
    """Optimize stop order preserving chronological slotStart windows with fog delay estimates."""
    if not stops:
        return {
            "orderedStops": [],
            "totalStops": 0,
            "totalDistanceKm": 0.0,
            "estimatedTravelMinutes": 0.0,
            "estimatedFogDelayMinutes": 0,
            "estimatedTotalMinutes": 0.0,
            "warnings": ["No active assigned deliveries found for this agent and date."],
            "twoOptSwaps": 0,
        }

    # Map stop index in `distance_matrix` (0 is depot, 1..N are stops)
    slot_groups: dict[str, list[int]] = defaultdict(list)
    tie_breakers: dict[int, str] = {}
    for pos, stop in enumerate(stops, start=1):
        slot_groups[stop["slotStart"]].append(pos)
        tie_breakers[pos] = str(stop["orderId"])

    ordered_indices: list[int] = []
    anchor_idx = 0
    total_swaps = 0

    for slot_key in sorted(slot_groups.keys()):
        group_indices = slot_groups[slot_key]
        nn_route = nearest_neighbour_slot(anchor_idx, group_indices, distance_matrix, tie_breakers)
        opt_route, swaps = two_opt_slot(anchor_idx, nn_route, distance_matrix)
        ordered_indices.extend(opt_route)
        total_swaps += swaps
        anchor_idx = opt_route[-1]

    first_slot_min = float(_slot_to_minutes(stops[ordered_indices[0] - 1]["slotStart"]))
    current_minutes = first_slot_min
    prev_idx = 0
    cumulative_km = 0.0
    total_travel_min = 0.0
    total_fog_delay_min = 0

    ordered_stops: list[dict[str, Any]] = []
    warnings: list[str] = []

    for seq, matrix_idx in enumerate(ordered_indices, start=1):
        stop = stops[matrix_idx - 1]
        leg_km = distance_matrix[prev_idx][matrix_idx]
        cumulative_km += leg_km
        leg_travel_min = (leg_km / average_speed_kmh) * 60.0
        vis_m = stop.get("visibilityM")
        fog_delay_min = fog_delay_estimate_minutes(vis_m)

        slot_start_min = float(_slot_to_minutes(stop["slotStart"]))
        slot_end_min = slot_start_min + slot_duration_minutes

        raw_arrival = current_minutes + leg_travel_min + fog_delay_min
        effective_arrival = max(raw_arrival, slot_start_min)
        eta_hhmm = _minutes_to_hhmm(effective_arrival)

        late_warning: str | None = None
        if effective_arrival > slot_end_min:
            minutes_late = int(round(effective_arrival - slot_end_min))
            late_warning = (
                f"Estimated arrival {eta_hhmm} exceeds slot window {stop['slotStart']}-"
                f"{_minutes_to_hhmm(slot_end_min)} by ~{minutes_late} min"
            )
            warnings.append(f"Stop {seq} ({stop['name']}): {late_warning}")

        if stop.get("risk") == "high":
            warnings.append(
                f"Stop {seq} ({stop['name']}): High-risk delivery (score {stop.get('riskScore')})"
            )
        if vis_m is None:
            warnings.append(
                f"Stop {seq} ({stop['name']}): Visibility forecast missing; fog delay assumed 0 min"
            )

        total_travel_min += leg_travel_min
        total_fog_delay_min += fog_delay_min
        current_minutes = effective_arrival + service_minutes_per_stop
        prev_idx = matrix_idx

        ordered_stops.append(
            {
                "sequence": seq,
                "orderId": stop["orderId"],
                "name": stop["name"],
                "address": stop["address"],
                "lat": round(float(stop["lat"]), 6),
                "lng": round(float(stop["lng"]), 6),
                "slotStart": stop["slotStart"],
                "status": stop["status"],
                "risk": stop.get("risk", "unknown"),
                "riskScore": stop.get("riskScore"),
                "visibilityM": vis_m,
                "forecastSource": stop.get("forecastSource"),
                "legDistanceKm": round(leg_km, 3),
                "cumulativeDistanceKm": round(cumulative_km, 3),
                "estimatedTravelMinutes": round(leg_travel_min, 1),
                "estimatedFogDelayMinutes": fog_delay_min,
                "estimatedArrivalTime": eta_hhmm,
                "lateRiskWarning": late_warning,
            }
        )

    total_service_min = len(ordered_stops) * service_minutes_per_stop
    return {
        "orderedStops": ordered_stops,
        "totalStops": len(ordered_stops),
        "totalDistanceKm": round(cumulative_km, 3),
        "estimatedTravelMinutes": round(total_travel_min, 1),
        "estimatedFogDelayMinutes": total_fog_delay_min,
        "estimatedTotalMinutes": round(total_travel_min + total_fog_delay_min + total_service_min, 1),
        "warnings": warnings,
        "twoOptSwaps": total_swaps,
    }
