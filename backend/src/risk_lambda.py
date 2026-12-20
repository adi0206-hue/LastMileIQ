"""AWS Lambda entrypoint for LastMileIQ delivery risk scoring.

Uses the exact same pure-Python `risk_engine` module as the local FastAPI service.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from risk_engine import score_batch, score_order

LOG = logging.getLogger(__name__)
LOG.setLevel(logging.INFO)


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Score single order or batch of orders using deterministic weather risk rules."""
    request_id = getattr(context, "aws_request_id", None)
    function_name = getattr(context, "function_name", None)

    if isinstance(event, str):
        event = json.loads(event)

    execution = {
        "provider": "aws",
        "executedOn": "aws_lambda",
        "isAws": True,
        "fallbackUsed": False,
        "functionName": function_name,
        "awsRequestId": request_id,
    }

    if isinstance(event, dict) and "items" in event:
        results = score_batch(event["items"])
        LOG.info("risk_lambda_batch count=%d request_id=%s", len(results), request_id)
        return {"results": results, "execution": execution}

    if not isinstance(event, dict) or "order" not in event:
        raise ValueError("Expected payload containing 'order' or 'items'")

    result = score_order(event["order"], event.get("forecast"))
    LOG.info(
        "risk_lambda_single order_id=%s risk=%s score=%s request_id=%s",
        result.get("orderId"),
        result.get("risk"),
        result.get("riskScore"),
        request_id,
    )
    return {"result": result, "execution": execution}
