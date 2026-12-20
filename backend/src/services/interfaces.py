"""Service interfaces allowing progressive AWS integrations without rewriting routes."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class AuthUser:
    """Authenticated user identity returned by an AuthServiceInterface."""

    id: str
    username: str
    display_name: str
    role: str
    auth_mode: str

    def to_dict(self) -> dict[str, str]:
        return {
            "id": self.id,
            "username": self.username,
            "displayName": self.display_name,
            "role": self.role,
            "authMode": self.auth_mode,
        }


class AuthenticationError(Exception):
    """Raised when credentials or bearer tokens are invalid, expired, or revoked."""


class AuthServiceInterface(ABC):
    """Authentication contract supporting local auth and future AWS Cognito."""

    mode_label: str
    is_aws: bool

    @abstractmethod
    def authenticate(self, username: str, password: str) -> tuple[str, AuthUser]:
        """Verify credentials and return (bearer_token, AuthUser)."""

    @abstractmethod
    def verify_token(self, token: str) -> AuthUser:
        """Validate bearer token and return AuthUser or raise AuthenticationError."""

    @abstractmethod
    def logout(self, token: str | None) -> None:
        """Invalidate a bearer token/session if provided."""


class RiskServiceInterface(ABC):
    """Weather risk scoring contract supporting local execution and AWS Lambda."""

    mode_label: str
    is_aws: bool

    @abstractmethod
    def score_one(
        self,
        order: dict[str, Any],
        forecast: dict[str, Any] | None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Score a single order and return (risk_result, execution_metadata)."""

    @abstractmethod
    def score_many(
        self,
        items: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Score a batch of {'order': ..., 'forecast': ...} items with execution metadata."""

    @abstractmethod
    def describe(self) -> dict[str, Any]:
        """Describe active risk engine configuration."""


class NotificationServiceInterface(ABC):
    """Notification contract supporting durable SQLite outbox + local queue/DLQ or AWS SQS/SNS."""

    mode_label: str
    is_aws: bool
    is_simulated: bool

    @abstractmethod
    def notify(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        dedupe_key: str | None = None,
        force_fail: bool = False,
    ) -> dict[str, Any]:
        """Durably record a notification in the outbox and publish via active provider."""

    @abstractmethod
    def recover_outbox(self, limit: int = 50) -> dict[str, int]:
        """Retry publishing any outbox items whose initial publish failed."""

    @abstractmethod
    def process_pending(self, limit: int = 25) -> dict[str, Any]:
        """Process due local notifications (no-op for AWS SQS worker mode)."""

    @abstractmethod
    def replay_dlq(self, dlq_id: str) -> dict[str, Any] | None:
        """Replay a local DLQ entry back into pending state."""

    @abstractmethod
    def get_reliability_status(self, limit: int = 50) -> dict[str, Any]:
        """Return observed provider status, local queue/outbox state, and optional real AWS metrics."""


class RouteServiceInterface(ABC):
    """Route optimization contract (local Haversine or Amazon Location Service)."""

    mode_label: str
    is_aws: bool

    @abstractmethod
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
        """Plan an ordered weather-aware route for one date and assigned agent."""

    @abstractmethod
    def describe(self) -> dict[str, Any]:
        """Describe active route optimization implementation."""
