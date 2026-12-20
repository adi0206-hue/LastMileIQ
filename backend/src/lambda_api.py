"""AWS Lambda entrypoint serving the full FastAPI app behind an API Gateway HTTP API (payload v2).

The FastAPI layer verifies Amazon Cognito access tokens itself, so public routes
(/api/health, /api/auth/login, /api/reschedule/*) and role checks live in one place.
The app is built once per execution environment (cold start) and reused.
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

LOG = logging.getLogger(__name__)
LOG.setLevel(logging.INFO)

_handler: Any | None = None


def _build_handler() -> Any:
    from mangum import Mangum

    from app import create_app
    from config import Settings

    settings = Settings.from_env()
    # Background schedulers need a long-lived process; never start them inside Lambda.
    application = create_app(settings)
    return Mangum(application, lifespan="off")


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    global _handler
    if _handler is None:
        _handler = _build_handler()
    return _handler(event, context)
