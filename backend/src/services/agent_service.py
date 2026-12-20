"""Delivery agent assignment and offline synchronization service."""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from repositories.interfaces import (
    ForecastRepositoryInterface,
    OrderNotFound,
    OrderRepositoryInterface,
    UserRepositoryInterface,
)
from risk_engine import location_cell, slot_hour_key
from schemas.agent import SyncEventIn
from services.interfaces import NotificationServiceInterface, RiskServiceInterface
from services.order_service import json_safe
from services.reschedule_service import hash_reschedule_token
from validation import InputError, iso_date

VALID_SYNC_ACTIONS = {"dispatch", "deliver", "fail"}

FAILURE_REASON_ALIASES: dict[str, str] = {
    "customer_unavailable": "customer_unavailable",
    "customer unavailable": "customer_unavailable",
    "incorrect_address": "incorrect_address",
    "incorrect address": "incorrect_address",
    "heavy_fog": "heavy_fog",
    "heavy fog": "heavy_fog",
}


def normalize_failure_reason(action: str, raw_reason: str | None) -> tuple[bool, str | None, str | None]:
    """Validate and normalize action + failure reason."""
    normalized_action = (action or "").strip().lower()
    if normalized_action not in VALID_SYNC_ACTIONS:
        return False, None, f"Unsupported action '{action}'. Must be one of: dispatch, deliver, fail"

    if normalized_action != "fail":
        cleaned = raw_reason.strip() if isinstance(raw_reason, str) and raw_reason.strip() else None
        return True, cleaned, None

    if not raw_reason or not isinstance(raw_reason, str):
        return (
            False,
            None,
            "Failure reason is required for 'fail' (Customer unavailable, Incorrect address, Heavy fog)",
        )
    key = raw_reason.strip().lower()
    canonical = FAILURE_REASON_ALIASES.get(key)
    if not canonical:
        return (
            False,
            None,
            "Invalid failure reason. Allowed: Customer unavailable, Incorrect address, Heavy fog",
        )
    return True, canonical, None


def validate_device_time(raw_device_time: str) -> str | None:
    """Validate ISO-8601 deviceTime string and return normalized UTC/ISO string or None."""
    if not raw_device_time or not isinstance(raw_device_time, str):
        return None
    text = raw_device_time.strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.isoformat()


class AgentSyncService:
    """Coordinates agent assignments, scoped deliveries, and ordered offline sync."""

    def __init__(
        self,
        orders: OrderRepositoryInterface,
        users: UserRepositoryInterface,
        forecasts: ForecastRepositoryInterface,
        risk: RiskServiceInterface,
        notifications: NotificationServiceInterface,
        *,
        reschedule_token_ttl_seconds: int = 86400,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.orders = orders
        self.users = users
        self.forecasts = forecasts
        self.risk = risk
        self.notifications = notifications
        self.reschedule_token_ttl_seconds = reschedule_token_ttl_seconds
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))

    def list_agents(self) -> list[dict[str, str]]:
        """List active delivery agents for owner assignment."""
        return [
            {
                "id": user.id,
                "username": user.username,
                "displayName": user.display_name,
            }
            for user in self.users.list_by_role("agent")
        ]

    def assign_order(
        self,
        order_id: str,
        *,
        agent_id: str | None = None,
        agent_username: str | None = None,
        actor_id: str,
    ) -> dict[str, Any]:
        """Assign an order to an active agent by agentId or agentUsername."""
        target_user = None
        if agent_id:
            target_user = self.users.get_by_id(agent_id.strip())
        elif agent_username:
            target_user = self.users.get_by_username(agent_username.strip())
        else:
            raise InputError("Provide agentId or agentUsername")

        if not target_user or not target_user.is_active or target_user.role != "agent":
            raise InputError("Target user must be an active delivery agent")

        updated = self.orders.assign_agent(order_id, target_user.id, actor_id)
        if not updated:
            raise OrderNotFound("Order not found")
        return json_safe(updated)

    def list_agent_orders(self, agent_id: str, raw_date: str | None = None) -> dict[str, Any]:
        """Return deliveries assigned only to the authenticated agent."""
        day = iso_date(raw_date) if raw_date else None
        items = self.orders.list_by_agent(agent_id, day)
        return {
            "items": json_safe(items),
            "counts": {
                "total": len(items),
                "pending": sum(o["status"] == "pending" for o in items),
                "dispatched": sum(o["status"] == "dispatched" for o in items),
                "delivered": sum(o["status"] == "delivered" for o in items),
                "failed": sum(o["status"] == "failed" for o in items),
            },
        }

    def sync_events(self, agent_id: str, events: list[SyncEventIn]) -> dict[str, Any]:
        """Process ordered offline device events atomically with dedupe and version checks."""
        # Process strictly in deviceTime order (preserving input order for ties).
        indexed_events = list(enumerate(events))

        def sort_key(pair: tuple[int, SyncEventIn]) -> tuple[str, int]:
            idx, ev = pair
            normalized_ts = validate_device_time(ev.deviceTime) or ev.deviceTime
            return (normalized_ts, idx)

        indexed_events.sort(key=sort_key)

        def evaluate_risk(candidate_order: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
            cell = location_cell(candidate_order["lat"], candidate_order["lng"])
            hour = slot_hour_key(candidate_order["date"], candidate_order["slotStart"])
            forecast = self.forecasts.get_effective(cell, hour)
            return self.risk.score_one(candidate_order, forecast)

        def issue_reschedule_token() -> tuple[str, str, str]:
            raw_token = secrets.token_urlsafe(32)
            token_hash = hash_reschedule_token(raw_token)
            expiry = (self._now_fn() + timedelta(seconds=self.reschedule_token_ttl_seconds)).isoformat()
            return raw_token, token_hash, expiry

        results: list[dict[str, Any]] = []
        last_execution: dict[str, Any] | None = None
        summary = {"applied": 0, "duplicate": 0, "conflict": 0, "rejected": 0}

        for _idx, ev in indexed_events:
            normalized_action = ev.action.strip().lower()
            valid_reason, canonical_reason, reason_err = normalize_failure_reason(normalized_action, ev.reason)
            if not valid_reason:
                summary["rejected"] += 1
                results.append(
                    {
                        "eventId": ev.eventId,
                        "orderId": ev.orderId,
                        "outcome": "rejected",
                        "error": reason_err,
                        "rescheduleOffered": False,
                    }
                )
                continue

            normalized_device_time = validate_device_time(ev.deviceTime)
            if not normalized_device_time:
                summary["rejected"] += 1
                results.append(
                    {
                        "eventId": ev.eventId,
                        "orderId": ev.orderId,
                        "outcome": "rejected",
                        "error": "deviceTime must be a valid ISO-8601 timestamp",
                        "rescheduleOffered": False,
                    }
                )
                continue

            now_iso = self._now_fn().isoformat()
            outcome_item, execution = self.orders.apply_agent_sync_event(
                agent_id=agent_id,
                event_id=ev.eventId.strip(),
                order_id=ev.orderId.strip(),
                expected_version=ev.expectedVersion,
                action=normalized_action,
                reason=canonical_reason,
                device_time=normalized_device_time,
                now_iso=now_iso,
                risk_evaluator=evaluate_risk,
                token_issuer=issue_reschedule_token,
            )

            outcome = outcome_item["outcome"]
            summary[outcome] += 1
            if execution is not None:
                last_execution = execution
            if outcome == "applied":
                order_after = outcome_item["order"]
                if order_after["status"] == "failed":
                    self.notifications.notify(
                        "reschedule_opportunity",
                        {
                            "orderId": ev.orderId,
                            "date": order_after["date"],
                            "slotStart": order_after["slotStart"],
                            "risk": order_after.get("risk"),
                            "riskScore": order_after.get("riskScore"),
                            "status": order_after["status"],
                            "reason": canonical_reason,
                            "rescheduleOffered": True,
                            "rescheduleExpiresAt": outcome_item.get("rescheduleExpiresAt"),
                        },
                        dedupe_key=f"reschedule_opportunity:{ev.orderId}:{ev.eventId}",
                    )
                else:
                    self.notifications.notify(
                        f"order_{order_after['status']}",
                        {
                            "orderId": ev.orderId,
                            "date": order_after["date"],
                            "slotStart": order_after["slotStart"],
                            "status": order_after["status"],
                        },
                        dedupe_key=f"order_{order_after['status']}:{ev.orderId}:{ev.eventId}",
                    )
            results.append(json_safe(outcome_item))

        return {
            "results": results,
            "summary": summary,
            "riskExecution": last_execution,
        }
