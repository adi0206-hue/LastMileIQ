"""Order business service delegating persistence, risk scoring, notifications, and idempotency."""
from __future__ import annotations

import hashlib
import json
import logging
from decimal import Decimal
from typing import Any

from repositories.interfaces import (
    ForecastRepositoryInterface,
    IdempotencyConflict,
    IdempotencyRepositoryInterface,
    OrderRepositoryInterface,
)
from repository import SlotFull
from risk_engine import location_cell, slot_hour_key
from services.interfaces import NotificationServiceInterface, RiskServiceInterface
from validation import InputError, iso_date, make_order, parse_csv

LOG = logging.getLogger(__name__)


def json_safe(value: Any) -> Any:
    """Convert Decimal values from shared domain validation into JSON-native numbers."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [json_safe(v) for v in value]
    return value


def compute_request_hash(payload: dict[str, Any]) -> str:
    """Compute canonical SHA-256 hash of a JSON request body for idempotency checks."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class OrderService:
    """Coordinates validation, atomic repository operations, risk scoring, and notifications."""

    def __init__(
        self,
        orders: OrderRepositoryInterface,
        notifications: NotificationServiceInterface,
        forecasts: ForecastRepositoryInterface | None = None,
        risk: RiskServiceInterface | None = None,
        idempotency: IdempotencyRepositoryInterface | None = None,
    ) -> None:
        self.orders = orders
        self.notifications = notifications
        self.forecasts = forecasts
        self.risk = risk
        self.idempotency = idempotency

    def _apply_initial_risk(self, order: dict[str, Any]) -> dict[str, Any]:
        if self.forecasts is None or self.risk is None:
            return order
        cell = location_cell(order["lat"], order["lng"])
        hour = slot_hour_key(order["date"], order["slotStart"])
        forecast = self.forecasts.get_effective(cell, hour)
        if forecast is None:
            return order
        scored, execution = self.risk.score_one(order, forecast)
        order["risk"] = scored["risk"]
        order["riskScore"] = scored["riskScore"]
        order["riskReason"] = scored["riskReason"]
        order["visibilityM"] = scored.get("visibilityM")
        order["forecastSource"] = scored.get("forecastSource")
        order["forecastFetchedAt"] = scored.get("forecastFetchedAt")
        order["riskExecutionMode"] = execution.get("executedOn", "local")
        return order

    def _notify_if_high_risk(self, order: dict[str, Any]) -> None:
        if order.get("risk") != "high":
            return
        dedupe = (
            f"high_risk:{order['orderId']}:{order['date']}:{order['slotStart']}:"
            f"{order.get('riskScore')}:{order.get('forecastSource') or 'none'}"
        )
        self.notifications.notify(
            "high_risk_detected",
            {
                "orderId": order["orderId"],
                "date": order["date"],
                "slotStart": order["slotStart"],
                "risk": order["risk"],
                "riskScore": order.get("riskScore"),
                "status": order.get("status"),
            },
            dedupe_key=dedupe,
        )

    def _check_idempotency(
        self,
        owner_id: str,
        route_key: str,
        idempotency_key: str | None,
        payload: dict[str, Any],
    ) -> tuple[str | None, dict[str, Any] | None]:
        if not idempotency_key or not idempotency_key.strip() or self.idempotency is None:
            return None, None
        clean_key = idempotency_key.strip()
        req_hash = compute_request_hash(payload)
        existing = self.idempotency.lookup(owner_id, route_key, clean_key)
        if existing is not None:
            if existing["requestHash"] != req_hash:
                raise IdempotencyConflict("Idempotency-Key reused with a different request payload")
            return req_hash, existing
        return req_hash, None

    def create_order(
        self,
        payload: dict[str, Any],
        actor_id: str,
        idempotency_key: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        req_hash, cached = self._check_idempotency(actor_id, "POST /api/orders", idempotency_key, payload)
        if cached is not None:
            return cached["responsePayload"], True

        order = self._apply_initial_risk(json_safe(make_order(payload)))
        created = json_safe(self.orders.create(order, actor_id))
        self._notify_if_high_risk(created)

        if req_hash and idempotency_key and self.idempotency is not None:
            self.idempotency.save_response(
                owner_id=actor_id,
                route_key="POST /api/orders",
                idempotency_key=idempotency_key.strip(),
                request_hash=req_hash,
                status_code=201,
                response_payload=created,
            )
        return created, False

    def import_csv(
        self,
        csv_text: Any,
        sample: Any,
        actor_id: str,
        idempotency_key: str | None = None,
    ) -> tuple[bool, dict[str, Any], bool]:
        payload_for_hash = {"csv": csv_text, "sample": sample}
        req_hash, cached = self._check_idempotency(
            actor_id, "POST /api/orders/import", idempotency_key, payload_for_hash
        )
        if cached is not None:
            return cached["statusCode"] == 200, cached["responsePayload"], True

        orders, errors = parse_csv(csv_text, sample)
        if errors:
            err_body = {"error": "CSV validation failed; no orders created", "rows": errors}
            return False, err_body, False

        created: list[str] = []
        for line, order in orders:
            try:
                prepared = self._apply_initial_risk(json_safe(order))
                saved = json_safe(self.orders.create(prepared, actor_id))
                created.append(saved["orderId"])
                self._notify_if_high_risk(saved)
            except SlotFull as exc:
                errors.append({"row": line, "error": str(exc)})
            except Exception:
                LOG.exception("csv_row_write_failed row=%s", line)
                errors.append({"row": line, "error": "Write result uncertain; inspect orders before retrying"})

        response_body = {"created": len(created), "orderIds": created, "errors": errors}
        if req_hash and idempotency_key and self.idempotency is not None:
            self.idempotency.save_response(
                owner_id=actor_id,
                route_key="POST /api/orders/import",
                idempotency_key=idempotency_key.strip(),
                request_hash=req_hash,
                status_code=200,
                response_payload=response_body,
            )
        return True, response_body, False

    def list_orders(self, raw_date: str | None) -> dict[str, Any]:
        day = iso_date(raw_date)
        items = self.orders.list_by_date(day)
        items.sort(key=lambda item: (item["slotStart"], item["orderId"]))
        return {
            "items": json_safe(items),
            "counts": {
                "total": len(items),
                "delivered": sum(item["status"] == "delivered" for item in items),
                "highRisk": sum(item.get("risk") == "high" for item in items),
                "mediumRisk": sum(item.get("risk") == "medium" for item in items),
                "lowRisk": sum(item.get("risk") == "low" for item in items),
                "unknownRisk": sum(item.get("risk", "unknown") == "unknown" for item in items),
                "rescheduled": sum(bool(item.get("rescheduledAt")) for item in items),
            },
            "riskProvider": self.risk.describe() if self.risk else None,
        }

    def get_order(self, order_id: str) -> dict[str, Any] | None:
        if not order_id or not order_id.strip():
            raise InputError("Missing order id")
        item = self.orders.get(order_id)
        return json_safe(item) if item else None
