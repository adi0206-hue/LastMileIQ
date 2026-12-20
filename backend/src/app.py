"""FastAPI application entrypoint assembling configuration, services, workers, and routers."""
from __future__ import annotations

import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from config import Settings
from repositories import (
    ConcurrencyConflict,
    ExpiredRescheduleToken,
    IdempotencyConflict,
    InvalidRescheduleState,
    InvalidRescheduleToken,
    OrderNotFound,
)
from repository import SlotFull
from routers import (
    agent_router,
    auth_router,
    health_router,
    notifications_router,
    orders_router,
    reschedule_router,
    routes_router,
    weather_router,
)
from services.interfaces import AuthenticationError
from services.registry import build_registry
from validation import InputError

LOG = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application for the configured (AWS by default) adapters."""
    cfg = settings or Settings.from_env()
    registry = build_registry(cfg)

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        scheduler = None
        if cfg.enable_weather_scheduler or cfg.enable_notification_worker:
            from apscheduler.schedulers.background import BackgroundScheduler

            scheduler = BackgroundScheduler(timezone="Asia/Kolkata")
            if cfg.enable_weather_scheduler:
                scheduler.add_job(
                    registry.weather.refresh_for_pending_orders,
                    trigger="interval",
                    minutes=cfg.weather_refresh_minutes,
                    id="hourly_weather_refresh",
                    replace_existing=True,
                    max_instances=1,
                )
            if cfg.enable_notification_worker:
                scheduler.add_job(
                    registry.notifications.process_pending,
                    trigger="interval",
                    seconds=cfg.notification_worker_interval_seconds,
                    id="notification_outbox_worker",
                    replace_existing=True,
                    max_instances=1,
                )
            scheduler.start()
            application.state.scheduler = scheduler
            LOG.info("Started APScheduler background jobs")
        try:
            yield
        finally:
            if scheduler is not None and scheduler.running:
                scheduler.shutdown(wait=False)

    app = FastAPI(title="LastMileIQ API", version="0.5.0", lifespan=lifespan)
    app.state.registry = registry
    app.state.scheduler = None

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["authorization", "content-type", "idempotency-key"],
        expose_headers=["x-idempotent-replay"],
    )

    @app.exception_handler(InputError)
    async def handle_input_error(_request: Request, exc: InputError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"error": str(exc)})

    @app.exception_handler(RequestValidationError)
    async def handle_request_validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(part) for part in first.get("loc", []) if part != "body")
        msg = first.get("msg", "Invalid request payload")
        detail = f"{loc}: {msg}" if loc else msg
        return JSONResponse(status_code=400, content={"error": detail})

    @app.exception_handler(OrderNotFound)
    async def handle_order_not_found(_request: Request, exc: OrderNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"error": str(exc)})

    @app.exception_handler(InvalidRescheduleToken)
    async def handle_invalid_reschedule_token(_request: Request, exc: InvalidRescheduleToken) -> JSONResponse:
        return JSONResponse(status_code=403, content={"error": str(exc)})

    @app.exception_handler(ExpiredRescheduleToken)
    async def handle_expired_reschedule_token(_request: Request, exc: ExpiredRescheduleToken) -> JSONResponse:
        return JSONResponse(status_code=410, content={"error": str(exc)})

    @app.exception_handler(SlotFull)
    async def handle_slot_full(_request: Request, exc: SlotFull) -> JSONResponse:
        return JSONResponse(status_code=409, content={"error": str(exc)})

    @app.exception_handler(InvalidRescheduleState)
    async def handle_invalid_reschedule_state(_request: Request, exc: InvalidRescheduleState) -> JSONResponse:
        return JSONResponse(status_code=409, content={"error": str(exc)})

    @app.exception_handler(ConcurrencyConflict)
    async def handle_concurrency_conflict(_request: Request, exc: ConcurrencyConflict) -> JSONResponse:
        return JSONResponse(status_code=409, content={"error": str(exc)})

    @app.exception_handler(IdempotencyConflict)
    async def handle_idempotency_conflict(_request: Request, exc: IdempotencyConflict) -> JSONResponse:
        return JSONResponse(status_code=409, content={"error": str(exc)})

    @app.exception_handler(AuthenticationError)
    async def handle_auth_error(_request: Request, exc: AuthenticationError) -> JSONResponse:
        return JSONResponse(status_code=401, content={"error": str(exc)})

    @app.exception_handler(RuntimeError)
    async def handle_runtime_error(_request: Request, exc: RuntimeError) -> JSONResponse:
        return JSONResponse(status_code=502, content={"error": str(exc)})

    @app.exception_handler(HTTPException)
    async def handle_http_exception(_request: Request, exc: HTTPException) -> JSONResponse:
        if isinstance(exc.detail, dict) and "error" in exc.detail:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)
        return JSONResponse(status_code=exc.status_code, content={"error": str(exc.detail)})

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_request: Request, _exc: Exception) -> JSONResponse:
        LOG.exception("unhandled_api_error")
        return JSONResponse(status_code=500, content={"error": "Internal server error"})

    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(orders_router)
    app.include_router(weather_router)
    app.include_router(reschedule_router)
    app.include_router(agent_router)
    app.include_router(notifications_router)
    app.include_router(routes_router)

    return app


_default_app: FastAPI | None = None


def __getattr__(name: str):
    """Lazily build the module-level ``app`` so importing this module never needs AWS configuration."""
    global _default_app
    if name == "app":
        if _default_app is None:
            _default_app = create_app()
        return _default_app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
