"""Backend runtime configuration.

`APP_MODE` selects the defaults for every adapter:

* ``aws`` (default): DynamoDB storage, Amazon Cognito auth, AWS Lambda risk scoring,
  SQS -> Lambda -> SNS notifications (+ CloudWatch) and Amazon Location routing.
* ``local``: SQLite storage, local HMAC auth, rule-engine risk scoring, a simulated
  SQLite queue/DLQ and Haversine routing. Requires zero AWS credentials.

Any individual adapter can still be overridden with its own environment variable.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
DEFAULT_SQLITE_PATH = (BACKEND_DIR / "lastmileiq.db").as_posix()
DEV_FALLBACK_SECRET = "local-dev-only-secret-change-in-production"
VALID_APP_MODES = ("aws", "local")


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _as_list(value: str | None, default: list[str]) -> list[str]:
    if not value:
        return list(default)
    items = [item.strip() for item in value.split(",") if item.strip()]
    return items or list(default)


def _is_lambda_runtime() -> bool:
    return bool(os.getenv("AWS_LAMBDA_FUNCTION_NAME"))


def load_env_file(path: str | os.PathLike[str] | None = None) -> list[str]:
    """Load KEY=VALUE lines from backend/.env into os.environ (real environment variables win).

    Set LASTMILEIQ_ENV_FILE to point elsewhere, or to an empty string to disable. Skipped inside Lambda,
    where configuration comes from the function's environment. Returns the names that were set.
    """
    if _is_lambda_runtime():
        return []
    if path is None:
        override = os.environ.get("LASTMILEIQ_ENV_FILE")
        if override is not None and override.strip() == "":
            return []
        path = override or (BACKEND_DIR / ".env")
    env_path = Path(path)
    if not env_path.is_file():
        return []
    loaded: list[str] = []
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value
            loaded.append(key)
    return loaded


@dataclass(frozen=True)
class Settings:
    """Application settings loaded from environment variables."""

    app_mode: str = "local"
    database_url: str = f"sqlite:///{DEFAULT_SQLITE_PATH}"
    default_slot_capacity: int = 8

    auth_mode: str = "local"
    auth_secret: str = DEV_FALLBACK_SECRET
    auth_token_ttl_seconds: int = 43200
    seed_demo_users: bool = True
    demo_owner_password: str = "OwnerDemo!2026"
    demo_agent_password: str = "AgentDemo!2026"

    cognito_user_pool_id: str = ""
    cognito_app_client_id: str = ""
    cognito_aws_timeout_seconds: float = 5.0

    storage_backend: str = "sqlite"
    orders_table: str = ""
    slots_table: str = ""
    events_table: str = ""
    forecasts_table: str = ""
    notifications_table: str = ""
    idempotency_table: str = ""
    dynamodb_aws_timeout_seconds: float = 5.0

    weather_provider: str = "open_meteo"
    open_meteo_url: str = "https://api.open-meteo.com/v1/forecast"
    weather_timeout_seconds: float = 8.0
    forecast_ttl_seconds: int = 3600
    enable_weather_scheduler: bool = True
    weather_refresh_minutes: int = 60

    risk_provider: str = "local"
    risk_lambda_function_name: str = ""
    risk_lambda_timeout_seconds: float = 5.0
    risk_lambda_allow_fallback: bool = True

    reschedule_token_ttl_seconds: int = 86400
    slot_schedule: tuple[str, ...] = ("09:00", "12:00", "15:00", "18:00")

    notification_provider: str = "local"
    notification_queue_url: str = ""
    notification_dlq_url: str = ""
    notification_dlq_alarm_name: str = ""
    notification_aws_timeout_seconds: float = 5.0
    notification_max_attempts: int = 3
    notification_retry_delay_seconds: int = 10
    enable_notification_worker: bool = True
    notification_worker_interval_seconds: int = 10
    allow_demo_forced_failure: bool = False
    force_notification_failure: bool = False

    route_provider: str = "local"
    route_calculator_name: str = ""
    route_aws_timeout_seconds: float = 5.0
    route_aws_allow_fallback: bool = True
    default_depot_lat: float = 27.1767
    default_depot_lng: float = 78.0081
    default_slot_duration_minutes: int = 120

    enable_aws_cloudwatch: bool = False
    aws_region: str = "ap-south-1"

    allowed_origins: list[str] = field(
        default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"]
    )

    @property
    def enable_aws_lambda_risk(self) -> bool:
        return self.risk_provider in {"aws", "aws_lambda"}

    @property
    def enable_aws_sqs_sns(self) -> bool:
        return self.notification_provider in {"aws", "aws_sqs"}

    @property
    def enable_aws_location(self) -> bool:
        return self.route_provider in {"aws", "aws_location"}

    @property
    def uses_dynamodb(self) -> bool:
        return self.storage_backend == "dynamodb"

    @property
    def uses_cognito(self) -> bool:
        return self.auth_mode == "cognito"

    @property
    def needs_sqlite(self) -> bool:
        """SQLite is only initialised when storage or local auth actually need it."""
        return self.storage_backend == "sqlite" or self.auth_mode == "local"

    def missing_aws_settings(self) -> list[str]:
        """Names of required environment variables that the selected adapters still need."""
        missing: list[str] = []
        if self.uses_dynamodb:
            for name, value in (
                ("ORDERS_TABLE", self.orders_table),
                ("SLOTS_TABLE", self.slots_table),
                ("EVENTS_TABLE", self.events_table),
                ("FORECASTS_TABLE", self.forecasts_table),
                ("NOTIFICATIONS_TABLE", self.notifications_table),
                ("IDEMPOTENCY_TABLE", self.idempotency_table),
            ):
                if not value:
                    missing.append(name)
        if self.uses_cognito:
            if not self.cognito_user_pool_id:
                missing.append("COGNITO_USER_POOL_ID")
            if not self.cognito_app_client_id:
                missing.append("COGNITO_APP_CLIENT_ID")
        if self.enable_aws_lambda_risk and not self.risk_lambda_function_name:
            missing.append("RISK_LAMBDA_FUNCTION_NAME")
        if self.enable_aws_sqs_sns and not self.notification_queue_url:
            missing.append("NOTIFICATION_QUEUE_URL")
        if self.enable_aws_location and not self.route_calculator_name:
            missing.append("ROUTE_CALCULATOR_NAME")
        return missing

    @classmethod
    def from_env(cls) -> "Settings":
        load_env_file()
        app_mode = os.getenv("APP_MODE", "aws").strip().lower() or "aws"
        if app_mode not in VALID_APP_MODES:
            raise ValueError(f"APP_MODE must be one of {', '.join(VALID_APP_MODES)} (got '{app_mode}')")
        aws = app_mode == "aws"

        def pick(name: str, local_default: str, aws_default: str) -> str:
            return os.getenv(name, "").strip().lower() or (aws_default if aws else local_default)

        auth_mode = pick("AUTH_MODE", "local", "cognito")
        auth_secret = os.getenv("AUTH_SECRET", "").strip()
        if not auth_secret:
            if auth_mode == "local" and app_mode != "local":
                raise RuntimeError("AUTH_SECRET must be set when AUTH_MODE=local and APP_MODE is not 'local'")
            auth_secret = DEV_FALLBACK_SECRET

        capacity = int(os.getenv("DEFAULT_SLOT_CAPACITY", "8"))
        if capacity < 1:
            raise ValueError("DEFAULT_SLOT_CAPACITY must be at least 1")

        ttl = int(os.getenv("AUTH_TOKEN_TTL_SECONDS", "43200"))
        if ttl < 60:
            raise ValueError("AUTH_TOKEN_TTL_SECONDS must be at least 60")

        risk_provider = os.getenv("RISK_PROVIDER", "").strip().lower()
        if not risk_provider:
            legacy_risk = os.getenv("ENABLE_AWS_LAMBDA_RISK")
            if legacy_risk is not None:
                risk_provider = "aws" if _as_bool(legacy_risk, False) else "local"
            else:
                risk_provider = "aws" if aws else "local"

        notification_provider = os.getenv("NOTIFICATION_PROVIDER", "").strip().lower()
        if not notification_provider:
            legacy_sqs = os.getenv("ENABLE_AWS_SQS_SNS")
            legacy_backend = os.getenv("NOTIFICATION_BACKEND", "").strip().lower()
            if legacy_sqs is not None:
                notification_provider = "aws" if _as_bool(legacy_sqs, False) else "local"
            elif legacy_backend:
                notification_provider = "aws" if legacy_backend in {"aws", "aws_sqs"} else "local"
            else:
                notification_provider = "aws" if aws else "local"

        route_provider = os.getenv("ROUTE_PROVIDER", "").strip().lower()
        if not route_provider:
            legacy_route = os.getenv("ROUTE_BACKEND", "").strip().lower()
            if legacy_route:
                route_provider = "aws" if legacy_route in {"aws", "aws_location"} else "local"
            else:
                route_provider = "aws" if aws else "local"

        on_lambda = _is_lambda_runtime()
        # APScheduler jobs need a long-lived process; they cannot run inside a Lambda invocation.
        scheduler_default = not on_lambda

        settings = cls(
            app_mode=app_mode,
            database_url=os.getenv("DATABASE_URL", f"sqlite:///{DEFAULT_SQLITE_PATH}"),
            default_slot_capacity=capacity,
            auth_mode=auth_mode,
            auth_secret=auth_secret,
            auth_token_ttl_seconds=ttl,
            seed_demo_users=_as_bool(os.getenv("SEED_DEMO_USERS"), default=(app_mode == "local")),
            demo_owner_password=os.getenv("DEMO_OWNER_PASSWORD", "OwnerDemo!2026"),
            demo_agent_password=os.getenv("DEMO_AGENT_PASSWORD", "AgentDemo!2026"),
            cognito_user_pool_id=os.getenv("COGNITO_USER_POOL_ID", "").strip(),
            cognito_app_client_id=os.getenv("COGNITO_APP_CLIENT_ID", "").strip(),
            cognito_aws_timeout_seconds=float(os.getenv("COGNITO_AWS_TIMEOUT_SECONDS", "5.0")),
            storage_backend=pick("STORAGE_BACKEND", "sqlite", "dynamodb"),
            orders_table=os.getenv("ORDERS_TABLE", "").strip(),
            slots_table=os.getenv("SLOTS_TABLE", "").strip(),
            events_table=os.getenv("EVENTS_TABLE", "").strip(),
            forecasts_table=os.getenv("FORECASTS_TABLE", "").strip(),
            notifications_table=os.getenv("NOTIFICATIONS_TABLE", "").strip(),
            idempotency_table=os.getenv("IDEMPOTENCY_TABLE", "").strip(),
            dynamodb_aws_timeout_seconds=float(os.getenv("DYNAMODB_AWS_TIMEOUT_SECONDS", "5.0")),
            weather_provider=os.getenv("WEATHER_PROVIDER", "open_meteo").strip().lower() or "open_meteo",
            open_meteo_url=os.getenv("OPEN_METEO_URL", "https://api.open-meteo.com/v1/forecast").strip(),
            weather_timeout_seconds=float(os.getenv("WEATHER_TIMEOUT_SECONDS", "8.0")),
            forecast_ttl_seconds=int(os.getenv("FORECAST_TTL_SECONDS", "3600")),
            enable_weather_scheduler=_as_bool(os.getenv("ENABLE_WEATHER_SCHEDULER"), default=scheduler_default),
            weather_refresh_minutes=max(1, int(os.getenv("WEATHER_REFRESH_MINUTES", "60"))),
            risk_provider=risk_provider,
            risk_lambda_function_name=os.getenv("RISK_LAMBDA_FUNCTION_NAME", "").strip(),
            risk_lambda_timeout_seconds=float(os.getenv("RISK_LAMBDA_TIMEOUT_SECONDS", "5.0")),
            risk_lambda_allow_fallback=_as_bool(os.getenv("RISK_LAMBDA_ALLOW_FALLBACK"), default=True),
            reschedule_token_ttl_seconds=max(60, int(os.getenv("RESCHEDULE_TOKEN_TTL_SECONDS", "86400"))),
            slot_schedule=tuple(
                _as_list(os.getenv("SLOT_SCHEDULE"), ["09:00", "12:00", "15:00", "18:00"])
            ),
            notification_provider=notification_provider,
            notification_queue_url=os.getenv("NOTIFICATION_QUEUE_URL", "").strip(),
            notification_dlq_url=os.getenv("NOTIFICATION_DLQ_URL", "").strip(),
            notification_dlq_alarm_name=os.getenv("NOTIFICATION_DLQ_ALARM_NAME", "").strip(),
            notification_aws_timeout_seconds=float(os.getenv("NOTIFICATION_AWS_TIMEOUT_SECONDS", "5.0")),
            notification_max_attempts=max(1, int(os.getenv("NOTIFICATION_MAX_ATTEMPTS", "3"))),
            notification_retry_delay_seconds=max(0, int(os.getenv("NOTIFICATION_RETRY_DELAY_SECONDS", "10"))),
            enable_notification_worker=_as_bool(
                os.getenv("ENABLE_NOTIFICATION_WORKER"), default=scheduler_default
            ),
            notification_worker_interval_seconds=max(
                1, int(os.getenv("NOTIFICATION_WORKER_INTERVAL_SECONDS", "10"))
            ),
            allow_demo_forced_failure=_as_bool(os.getenv("ALLOW_DEMO_FORCED_FAILURE"), default=False),
            force_notification_failure=_as_bool(os.getenv("FORCE_NOTIFICATION_FAILURE"), default=False),
            route_provider=route_provider,
            route_calculator_name=os.getenv("ROUTE_CALCULATOR_NAME", "").strip(),
            route_aws_timeout_seconds=float(os.getenv("ROUTE_AWS_TIMEOUT_SECONDS", "5.0")),
            route_aws_allow_fallback=_as_bool(os.getenv("ROUTE_AWS_ALLOW_FALLBACK"), default=True),
            default_depot_lat=float(os.getenv("DEFAULT_DEPOT_LAT", "27.1767")),
            default_depot_lng=float(os.getenv("DEFAULT_DEPOT_LNG", "78.0081")),
            default_slot_duration_minutes=max(30, int(os.getenv("DEFAULT_SLOT_DURATION_MINUTES", "120"))),
            enable_aws_cloudwatch=_as_bool(os.getenv("ENABLE_AWS_CLOUDWATCH"), default=aws),
            aws_region=(
                os.getenv("AWS_REGION", "").strip()
                or os.getenv("AWS_DEFAULT_REGION", "").strip()
                or "ap-south-1"
            ),
            allowed_origins=_as_list(
                os.getenv("ALLOWED_ORIGINS"),
                ["http://localhost:5173", "http://127.0.0.1:5173"],
            ),
        )

        missing = settings.missing_aws_settings()
        if missing:
            raise RuntimeError(
                "Missing required AWS configuration: "
                + ", ".join(missing)
                + ". Deploy template.yaml and export its outputs (see README), "
                "or set APP_MODE=local to run on SQLite with no AWS credentials."
            )
        return settings
