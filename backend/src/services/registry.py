"""Service registry wiring repositories and services from Settings."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from config import Settings
from db import create_engine_and_session, init_db
from repositories import (
    DynamoDBForecastRepository,
    DynamoDBIdempotencyRepository,
    DynamoDBNotificationRepository,
    DynamoDBOrderRepository,
    ForecastRepositoryInterface,
    IdempotencyRepositoryInterface,
    NotificationRepositoryInterface,
    OrderRepositoryInterface,
    SQLiteForecastRepository,
    SQLiteIdempotencyRepository,
    SQLiteNotificationRepository,
    SQLiteOrderRepository,
    SQLiteUserRepository,
    UserRepositoryInterface,
)
from services.agent_service import AgentSyncService
from services.auth_service import LocalAuthService
from services.cognito_auth import CognitoAuthService, CognitoUserDirectory
from services.interfaces import (
    AuthServiceInterface,
    NotificationServiceInterface,
    RiskServiceInterface,
    RouteServiceInterface,
)
from services.notification_service import AwsNotificationService, LocalNotificationService
from services.order_service import OrderService
from services.reschedule_service import RescheduleService
from services.risk_service import AwsLambdaRiskService, LocalRiskService
from services.route_service import AwsLocationRouteService, LocalHaversineRouteService
from services.weather_service import WeatherService

LOG = logging.getLogger(__name__)


@dataclass
class ServiceRegistry:
    """Resolved repositories and services for the active runtime configuration."""

    settings: Settings
    orders_repo: OrderRepositoryInterface
    forecasts_repo: ForecastRepositoryInterface
    users_repo: UserRepositoryInterface
    notifications_repo: NotificationRepositoryInterface
    idempotency_repo: IdempotencyRepositoryInterface
    auth: AuthServiceInterface
    orders: OrderService
    risk: RiskServiceInterface
    weather: WeatherService
    reschedule: RescheduleService
    agent: AgentSyncService
    notifications: NotificationServiceInterface
    routes: RouteServiceInterface

    def status_summary(self) -> dict[str, Any]:
        return {
            "mode": self.settings.app_mode,
            "adapters": {
                "storage": {"backend": self.orders_repo.mode_label, "isAws": self.orders_repo.is_aws, "isSimulated": False},
                "auth": {"backend": self.auth.mode_label, "isAws": self.auth.is_aws, "isSimulated": False},
                "risk": {"backend": self.risk.mode_label, "isAws": self.risk.is_aws, "isSimulated": False},
                "notifications": {
                    "backend": self.notifications.mode_label,
                    "isAws": self.notifications.is_aws,
                    "isSimulated": self.notifications.is_simulated,
                },
                "routes": {
                    "backend": self.routes.mode_label,
                    "isAws": self.routes.is_aws,
                    "isSimulated": not self.routes.is_aws,
                },
            },
            "awsEnabled": {
                "dynamodb": self.orders_repo.is_aws,
                "cognito": self.auth.is_aws,
                "lambdaRisk": self.risk.is_aws,
                "sqsSns": self.notifications.is_aws,
                "location": self.routes.is_aws,
                "cloudwatch": self.notifications.is_aws and self.settings.enable_aws_cloudwatch,
            },
        }


def build_registry(settings: Settings) -> ServiceRegistry:
    """Initialize SQLite schema and wire local-first or explicitly enabled AWS adapters."""
    session_factory = None
    if settings.needs_sqlite:
        engine, session_factory = create_engine_and_session(settings.database_url)
        init_db(engine)

    region = settings.aws_region
    timeout = settings.dynamodb_aws_timeout_seconds

    if settings.storage_backend == "dynamodb":
        orders_repo: OrderRepositoryInterface = DynamoDBOrderRepository(
            orders_table=settings.orders_table,
            slots_table=settings.slots_table,
            events_table=settings.events_table,
            default_capacity=settings.default_slot_capacity,
            region_name=region,
            timeout_seconds=timeout,
        )
        forecasts_repo: ForecastRepositoryInterface = DynamoDBForecastRepository(
            settings.forecasts_table, region_name=region, timeout_seconds=timeout
        )
        notifications_repo: NotificationRepositoryInterface = DynamoDBNotificationRepository(
            settings.notifications_table, region_name=region, timeout_seconds=timeout
        )
        idempotency_repo: IdempotencyRepositoryInterface = DynamoDBIdempotencyRepository(
            settings.idempotency_table, region_name=region, timeout_seconds=timeout
        )
    elif settings.storage_backend == "sqlite":
        orders_repo = SQLiteOrderRepository(session_factory, default_capacity=settings.default_slot_capacity)
        forecasts_repo = SQLiteForecastRepository(session_factory)
        notifications_repo = SQLiteNotificationRepository(session_factory)
        idempotency_repo = SQLiteIdempotencyRepository(session_factory)
    else:
        raise ValueError(f"Unsupported STORAGE_BACKEND: {settings.storage_backend}")

    if settings.auth_mode == "cognito":
        user_repo: UserRepositoryInterface = CognitoUserDirectory(
            settings.cognito_user_pool_id,
            region_name=region,
            timeout_seconds=settings.cognito_aws_timeout_seconds,
        )
        auth_service: AuthServiceInterface = CognitoAuthService(
            user_pool_id=settings.cognito_user_pool_id,
            app_client_id=settings.cognito_app_client_id,
            region_name=region,
            timeout_seconds=settings.cognito_aws_timeout_seconds,
        )
    elif settings.auth_mode == "local":
        user_repo = SQLiteUserRepository(session_factory)
        local_auth = LocalAuthService(
            users=user_repo,
            secret=settings.auth_secret,
            token_ttl_seconds=settings.auth_token_ttl_seconds,
        )
        if settings.seed_demo_users:
            local_auth.ensure_user("owner-demo", settings.demo_owner_password, "owner", "Demo Owner")
            local_auth.ensure_user("agent-demo", settings.demo_agent_password, "agent", "Demo Agent")
            LOG.info("Seeded local demo users: owner-demo (owner), agent-demo (agent)")
        auth_service = local_auth
    else:
        raise ValueError(f"Unsupported AUTH_MODE: {settings.auth_mode}")

    if settings.risk_provider in {"aws", "aws_lambda"}:
        risk_service: RiskServiceInterface = AwsLambdaRiskService(
            function_name=settings.risk_lambda_function_name,
            region_name=settings.aws_region,
            timeout_seconds=settings.risk_lambda_timeout_seconds,
            allow_fallback=settings.risk_lambda_allow_fallback,
        )
    elif settings.risk_provider == "local":
        risk_service = LocalRiskService()
    else:
        raise ValueError(f"Unsupported RISK_PROVIDER: {settings.risk_provider}")

    if settings.notification_provider in {"aws", "aws_sqs"}:
        notification_service: NotificationServiceInterface = AwsNotificationService(
            repo=notifications_repo,
            queue_url=settings.notification_queue_url,
            dlq_url=settings.notification_dlq_url,
            dlq_alarm_name=settings.notification_dlq_alarm_name,
            region_name=settings.aws_region,
            timeout_seconds=settings.notification_aws_timeout_seconds,
            max_attempts=settings.notification_max_attempts,
            enable_cloudwatch=settings.enable_aws_cloudwatch,
            allow_demo_forced_failure=settings.allow_demo_forced_failure,
            force_failure_env=settings.force_notification_failure,
        )
    elif settings.notification_provider == "local":
        notification_service = LocalNotificationService(
            repo=notifications_repo,
            max_attempts=settings.notification_max_attempts,
            retry_delay_seconds=settings.notification_retry_delay_seconds,
            allow_demo_forced_failure=settings.allow_demo_forced_failure,
            force_failure_env=settings.force_notification_failure,
        )
    else:
        raise ValueError(f"Unsupported NOTIFICATION_PROVIDER: {settings.notification_provider}")

    if settings.route_provider in {"aws", "aws_location"}:
        route_service: RouteServiceInterface = AwsLocationRouteService(
            orders=orders_repo,
            forecasts=forecasts_repo,
            calculator_name=settings.route_calculator_name,
            region_name=settings.aws_region,
            timeout_seconds=settings.route_aws_timeout_seconds,
            allow_fallback=settings.route_aws_allow_fallback,
        )
    elif settings.route_provider == "local":
        route_service = LocalHaversineRouteService(orders=orders_repo, forecasts=forecasts_repo)
    else:
        raise ValueError(f"Unsupported ROUTE_PROVIDER: {settings.route_provider}")

    order_service = OrderService(
        orders=orders_repo,
        notifications=notification_service,
        forecasts=forecasts_repo,
        risk=risk_service,
        idempotency=idempotency_repo,
    )
    weather_service = WeatherService(
        forecasts=forecasts_repo,
        orders=orders_repo,
        risk=risk_service,
        notifications=notification_service,
        open_meteo_url=settings.open_meteo_url,
        timeout_seconds=settings.weather_timeout_seconds,
        forecast_ttl_seconds=settings.forecast_ttl_seconds,
    )
    reschedule_service = RescheduleService(
        orders=orders_repo,
        forecasts=forecasts_repo,
        risk=risk_service,
        notifications=notification_service,
        default_capacity=settings.default_slot_capacity,
        slot_schedule=settings.slot_schedule,
        token_ttl_seconds=settings.reschedule_token_ttl_seconds,
    )
    agent_service = AgentSyncService(
        orders=orders_repo,
        users=user_repo,
        forecasts=forecasts_repo,
        risk=risk_service,
        notifications=notification_service,
        reschedule_token_ttl_seconds=settings.reschedule_token_ttl_seconds,
    )

    return ServiceRegistry(
        settings=settings,
        orders_repo=orders_repo,
        forecasts_repo=forecasts_repo,
        users_repo=user_repo,
        notifications_repo=notifications_repo,
        idempotency_repo=idempotency_repo,
        auth=auth_service,
        orders=order_service,
        risk=risk_service,
        weather=weather_service,
        reschedule=reschedule_service,
        agent=agent_service,
        notifications=notification_service,
        routes=route_service,
    )
