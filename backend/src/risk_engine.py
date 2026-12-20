"""Pure-Python deterministic weather & delivery risk scoring engine.

Shared verbatim between the local FastAPI service and the AWS Lambda handler.
Uses only Python standard library modules so it runs identically in both environments.
"""
from __future__ import annotations

import re
from typing import Any


def location_cell(lat: float, lng: float) -> str:
    """Round coordinates to 2 decimal places (~1.1 km grid cell) for forecast caching."""
    return f"{round(float(lat), 2):.2f},{round(float(lng), 2):.2f}"


def parse_location_cell(cell: str) -> tuple[float, float]:
    """Parse and validate a 'lat,lng' location cell string."""
    if not isinstance(cell, str) or not re.fullmatch(r"-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?", cell.strip()):
        raise ValueError("locationCell must be formatted as 'lat,lng'")
    lat_str, lng_str = cell.strip().split(",", 1)
    lat = float(lat_str)
    lng = float(lng_str)
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        raise ValueError("locationCell coordinates out of bounds")
    return round(lat, 2), round(lng, 2)


def slot_hour_key(day: str, slot_start: str) -> str:
    """Convert Asia/Kolkata date (YYYY-MM-DD) and slotStart (HH:MM) to Open-Meteo hourly key."""
    if not isinstance(day, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        raise ValueError("date must be YYYY-MM-DD")
    if not isinstance(slot_start, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", slot_start):
        raise ValueError("slotStart must be HH:MM")
    return f"{day}T{slot_start[:2]}:00"


def classify_risk(score: int | None) -> str:
    """Classify numeric risk score into high/medium/low/unknown."""
    if score is None:
        return "unknown"
    if score >= 60:
        return "high"
    if score >= 35:
        return "medium"
    return "low"


def _format_visibility(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:.1f}"


def score_order(order: dict[str, Any], forecast: dict[str, Any] | None) -> dict[str, Any]:
    """Compute deterministic delivery risk score, classification, and explanatory reasons."""
    visibility_raw = None if forecast is None else forecast.get("visibilityM")
    forecast_source = None if forecast is None else forecast.get("source")
    forecast_fetched_at = None if forecast is None else forecast.get("fetchedAt")

    if visibility_raw is None:
        return {
            "orderId": order.get("orderId"),
            "risk": "unknown",
            "riskScore": None,
            "riskReason": ["Forecast unavailable for delivery slot."],
            "visibilityM": None,
            "forecastSource": forecast_source,
            "forecastFetchedAt": forecast_fetched_at,
        }

    visibility = float(visibility_raw)
    if visibility < 0:
        raise ValueError("visibilityM must be non-negative")

    reasons: list[str] = []
    vis_label = _format_visibility(visibility)

    if visibility < 200:
        score = 60
        reasons.append(f"Severe fog risk: visibility {vis_label}m (<200m): +60")
    elif visibility <= 500:
        score = 35
        reasons.append(f"Moderate fog risk: visibility {vis_label}m (200-500m): +35")
    else:
        score = 0
        reasons.append(f"Clear visibility: {vis_label}m (>500m): +0")

    failed_attempts = max(int(order.get("failedAttempts", 0) or 0), 0)
    attempt_points = min(failed_attempts * 10, 20)
    if attempt_points > 0:
        reasons.append(f"Previous failed attempts ({failed_attempts}): +{attempt_points}")
        score += attempt_points

    if not bool(order.get("customerConfirmed", False)):
        score += 10
        reasons.append("Customer confirmation pending: +10")

    if bool(order.get("incompleteAddress", False)):
        score += 10
        reasons.append("Incomplete address flagged: +10")

    if forecast_source == "simulated":
        reasons.append("Forecast source: simulated override")
    elif forecast_source == "stale_cache":
        reasons.append("Forecast source: preserved last available forecast (API stale)")

    capped_score = min(score, 100)
    return {
        "orderId": order.get("orderId"),
        "risk": classify_risk(capped_score),
        "riskScore": capped_score,
        "riskReason": reasons,
        "visibilityM": round(visibility, 2),
        "forecastSource": forecast_source,
        "forecastFetchedAt": forecast_fetched_at,
    }


def score_batch(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Score a list of {'order': ..., 'forecast': ...} items deterministically."""
    return [score_order(item["order"], item.get("forecast")) for item in items]
