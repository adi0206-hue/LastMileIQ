"""Intelligent slot recommendation and secure customer rescheduling service."""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from repositories.interfaces import (
    ExpiredRescheduleToken,
    ForecastRepositoryInterface,
    InvalidRescheduleState,
    InvalidRescheduleToken,
    OrderNotFound,
    OrderRepositoryInterface,
)
from risk_engine import location_cell, slot_hour_key
from schemas.reschedule import RescheduleActionRequest
from services.interfaces import NotificationServiceInterface, RiskServiceInterface
from services.order_service import json_safe
from validation import InputError, coord, iso_date, required_text

IST = ZoneInfo("Asia/Kolkata")


def hash_reschedule_token(raw_token: str) -> str:
    """Compute SHA-256 hex digest of a raw CSPRNG reschedule token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _visibility_status(visibility_m: float | None) -> str:
    if visibility_m is None:
        return "unknown"
    if visibility_m < 200:
        return "severe_fog"
    if visibility_m <= 500:
        return "moderate_fog"
    return "clear"


class RescheduleService:
    """Coordinates high-risk identification, slot recommendations, secure tokens, and atomic rescheduling."""

    def __init__(
        self,
        orders: OrderRepositoryInterface,
        forecasts: ForecastRepositoryInterface,
        risk: RiskServiceInterface,
        notifications: NotificationServiceInterface,
        *,
        default_capacity: int = 8,
        slot_schedule: tuple[str, ...] = ("09:00", "12:00", "15:00", "18:00"),
        token_ttl_seconds: int = 86400,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.orders = orders
        self.forecasts = forecasts
        self.risk = risk
        self.notifications = notifications
        self.default_capacity = default_capacity
        self.slot_schedule = slot_schedule
        self.token_ttl_seconds = token_ttl_seconds
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))

    def generate_link(self, order_id: str, actor_id: str) -> dict[str, str]:
        """Generate an expiring CSPRNG reschedule link for a high-risk or failed order."""
        order = self.orders.get(order_id)
        if not order:
            raise OrderNotFound("Order not found")
        if order.get("status") not in {"pending", "failed"}:
            raise InputError("Reschedule links can only be generated for pending or failed orders")
        if order.get("risk") != "high" and order.get("status") != "failed":
            raise InputError("Reschedule links are only issued for high-risk or failed deliveries")

        raw_token = secrets.token_urlsafe(32)
        token_hash = hash_reschedule_token(raw_token)
        expires_at = (self._now_fn() + timedelta(seconds=self.token_ttl_seconds)).isoformat()

        updated = self.orders.set_reschedule_token(
            order_id=order_id,
            token_hash=token_hash,
            token_expiry=expires_at,
            actor=actor_id,
        )
        if not updated:
            raise OrderNotFound("Order not found")

        self.notifications.notify(
            "reschedule_opportunity",
            {
                "orderId": order_id,
                "date": updated["date"],
                "slotStart": updated["slotStart"],
                "risk": updated.get("risk"),
                "riskScore": updated.get("riskScore"),
                "status": updated.get("status"),
                "rescheduleOffered": True,
                "rescheduleExpiresAt": expires_at,
            },
            dedupe_key=f"reschedule_opportunity:{order_id}:{token_hash[:16]}",
        )

        return {
            "orderId": order_id,
            "token": raw_token,
            "rescheduleUrl": f"/reschedule/{order_id}?token={raw_token}",
            "expiresAt": expires_at,
        }

    def recommend_slots(self, order: dict[str, Any]) -> list[dict[str, Any]]:
        """Rank eligible alternative slots by better visibility, remaining capacity, and schedule."""
        base_day = date.fromisoformat(order["date"])
        candidate_dates = [base_day.isoformat(), (base_day + timedelta(days=1)).isoformat()]
        slot_map = self.orders.list_slots_for_dates(candidate_dates)

        cell = location_cell(order["lat"], order["lng"])
        current_hour = slot_hour_key(order["date"], order["slotStart"])
        current_forecast = self.forecasts.get_effective(cell, current_hour)
        current_vis = None if current_forecast is None else current_forecast.get("visibilityM")

        now_ist = self._now_fn().astimezone(IST)
        today_ist_str = now_ist.date().isoformat()

        recommendations: list[dict[str, Any]] = []
        for day_str in candidate_dates:
            for slot_start in self.slot_schedule:
                if day_str == order["date"] and slot_start == order["slotStart"]:
                    continue

                # Skip slots already in the past for today/future schedules.
                if order["date"] >= today_ist_str:
                    slot_dt = datetime.fromisoformat(f"{day_str}T{slot_start}:00").replace(tzinfo=IST)
                    if slot_dt <= now_ist:
                        continue

                slot_info = slot_map.get((day_str, slot_start))
                capacity = slot_info["capacity"] if slot_info else self.default_capacity
                booked = slot_info["booked"] if slot_info else 0
                remaining = capacity - booked
                if remaining <= 0:
                    continue

                hour = slot_hour_key(day_str, slot_start)
                forecast = self.forecasts.get_effective(cell, hour)
                vis = None if forecast is None else forecast.get("visibilityM")
                source = None if forecast is None else forecast.get("source")

                if vis is not None and (current_vis is None or vis > current_vis):
                    better = True
                    tier = 0
                    reason = (
                        f"Better visibility ({int(vis)}m vs {int(current_vis)}m) · {remaining}/{capacity} spots open"
                        if current_vis is not None
                        else f"Known visibility ({int(vis)}m) · {remaining}/{capacity} spots open"
                    )
                elif vis is None:
                    better = False
                    tier = 1
                    reason = f"Visibility unknown · {remaining}/{capacity} spots open"
                else:
                    better = False
                    tier = 2
                    reason = f"Visibility {int(vis)}m (not improved) · {remaining}/{capacity} spots open"

                recommendations.append(
                    {
                        "date": day_str,
                        "slotStart": slot_start,
                        "hour": hour,
                        "remainingCapacity": remaining,
                        "capacity": capacity,
                        "booked": booked,
                        "visibilityM": vis,
                        "visibilityStatus": _visibility_status(vis),
                        "forecastSource": source,
                        "betterVisibility": better,
                        "reason": reason,
                        "_sortKey": (
                            tier,
                            -(vis if vis is not None else -1.0),
                            -remaining,
                            day_str,
                            slot_start,
                        ),
                    }
                )

        recommendations.sort(key=lambda item: item["_sortKey"])
        for item in recommendations:
            item.pop("_sortKey", None)
        return recommendations

    def _verify_record_access(self, order_id: str, raw_token: str | None) -> dict[str, Any]:
        if not raw_token or not isinstance(raw_token, str) or not raw_token.strip():
            raise InvalidRescheduleToken("Missing reschedule token")
        record = self.orders.get_reschedule_record(order_id)
        if not record:
            raise OrderNotFound("Order not found")
        if record.get("status") not in {"pending", "failed"}:
            raise InvalidRescheduleState("Only pending or failed orders can be rescheduled")

        stored_hash = record.get("rescheduleTokenHash")
        provided_hash = hash_reschedule_token(raw_token.strip())
        if not stored_hash or not hmac.compare_digest(stored_hash, provided_hash):
            raise InvalidRescheduleToken("Invalid or already used reschedule token")

        expiry = record.get("tokenExpiry")
        if not expiry or datetime.fromisoformat(expiry) < self._now_fn():
            raise ExpiredRescheduleToken("Reschedule link has expired")
        return record

    def get_public_view(self, order_id: str, raw_token: str | None) -> dict[str, Any]:
        """Validate token and return minimal whitelisted customer fields + slot recommendations."""
        record = self._verify_record_access(order_id, raw_token)
        recommendations = self.recommend_slots(record)
        return {
            "orderId": record["orderId"],
            "customerName": record["name"],
            "address": record["address"],
            "lat": record["lat"],
            "lng": record["lng"],
            "date": record["date"],
            "slotStart": record["slotStart"],
            "status": record["status"],
            "risk": record["risk"],
            "riskScore": record.get("riskScore"),
            "riskReason": record.get("riskReason") or [],
            "visibilityM": record.get("visibilityM"),
            "forecastSource": record.get("forecastSource"),
            "customerConfirmed": record["customerConfirmed"],
            "incompleteAddress": record.get("incompleteAddress", False),
            "rescheduledAt": record.get("rescheduledAt"),
            "version": record["version"],
            "tokenExpiresAt": record["tokenExpiry"],
            "recommendations": recommendations,
        }

    def submit_action(self, order_id: str, payload: RescheduleActionRequest) -> dict[str, Any]:
        """Validate token + action inputs and commit atomic slot/order/risk/audit transaction."""
        record = self._verify_record_access(order_id, payload.token)
        action = payload.action

        new_date: str | None = None
        new_slot_start: str | None = None
        if action == "reschedule":
            if not payload.newDate or not payload.newSlotStart:
                raise InputError("newDate and newSlotStart are required for rescheduling")
            new_date = iso_date(payload.newDate)
            new_slot_start = required_text({"slotStart": payload.newSlotStart}, "slotStart", 5)
            if new_slot_start not in self.slot_schedule:
                raise InputError(f"newSlotStart must be one of: {', '.join(self.slot_schedule)}")
            if new_date == record["date"] and new_slot_start == record["slotStart"]:
                raise InputError("Selected slot matches your current slot; use confirm action instead")

        new_address: str | None = None
        new_lat: float | None = None
        new_lng: float | None = None
        wants_address_update = (
            action == "correct_address"
            or payload.address is not None
            or payload.lat is not None
            or payload.lng is not None
        )
        if wants_address_update:
            new_address = required_text({"address": payload.address}, "address", 300)
            if payload.lat is None or payload.lng is None:
                raise InputError("Valid lat and lng coordinates are required when updating address")
            new_lat = float(coord(payload.lat, "lat", 90))
            new_lng = float(coord(payload.lng, "lng", 180))

        def evaluate_risk(candidate_order: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
            cell = location_cell(candidate_order["lat"], candidate_order["lng"])
            hour = slot_hour_key(candidate_order["date"], candidate_order["slotStart"])
            forecast = self.forecasts.get_effective(cell, hour)
            return self.risk.score_one(candidate_order, forecast)

        now_iso = self._now_fn().isoformat()
        updated_order, execution = self.orders.apply_reschedule_transaction(
            order_id=order_id,
            token_hash_provided=hash_reschedule_token(payload.token.strip()),
            now_iso=now_iso,
            action=action,
            new_date=new_date,
            new_slot_start=new_slot_start,
            new_address=new_address,
            new_lat=new_lat,
            new_lng=new_lng,
            risk_evaluator=evaluate_risk,
        )
        self.notifications.notify(f"order_{action}", {"orderId": order_id})
        return {
            "action": action,
            "order": json_safe(updated_order),
            "riskExecution": execution,
        }
