"""Local and AWS Lambda risk scoring service implementations.

Both LocalRiskService and AwsLambdaRiskService share the pure-Python `risk_engine` module.
AWS clients (boto3) are only imported and initialized when RISK_PROVIDER=aws is selected.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from risk_engine import score_batch, score_order
from services.interfaces import RiskServiceInterface

LOG = logging.getLogger(__name__)


class LocalRiskService(RiskServiceInterface):
    """Local deterministic rule-based risk engine (requires zero AWS credentials)."""

    mode_label = "local_rule_engine"
    is_aws = False

    def _execution_meta(self) -> dict[str, Any]:
        return {
            "provider": "local",
            "executedOn": "local",
            "isAws": False,
            "fallbackUsed": False,
            "fallbackReason": None,
        }

    def score_one(
        self,
        order: dict[str, Any],
        forecast: dict[str, Any] | None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        return score_order(order, forecast), self._execution_meta()

    def score_many(
        self,
        items: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return score_batch(items), self._execution_meta()

    def describe(self) -> dict[str, Any]:
        return {
            "provider": "local",
            "backend": self.mode_label,
            "isAws": False,
        }


class AwsLambdaRiskService(RiskServiceInterface):
    """Invokes the deployed AWS Lambda risk engine via Boto3 with explicit fallback handling."""

    mode_label = "aws_lambda"
    is_aws = True

    def __init__(
        self,
        function_name: str,
        region_name: str = "ap-south-1",
        timeout_seconds: float = 5.0,
        allow_fallback: bool = True,
        lambda_client: Any | None = None,
    ) -> None:
        self.function_name = function_name
        self.region_name = region_name
        self.timeout_seconds = timeout_seconds
        self.allow_fallback = allow_fallback
        self._client = lambda_client

    def _get_client(self) -> Any:
        if self._client is None:
            import boto3
            from botocore.config import Config

            cfg = Config(
                region_name=self.region_name,
                connect_timeout=self.timeout_seconds,
                read_timeout=self.timeout_seconds,
                retries={"max_attempts": 1},
            )
            self._client = boto3.client("lambda", region_name=self.region_name, config=cfg)
        return self._client

    def _invoke_lambda(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.function_name:
            raise RuntimeError("RISK_LAMBDA_FUNCTION_NAME is not configured")

        client = self._get_client()
        response = client.invoke(
            FunctionName=self.function_name,
            InvocationType="RequestResponse",
            Payload=json.dumps(payload).encode("utf-8"),
        )
        raw_stream = response.get("Payload")
        raw_body = raw_stream.read().decode("utf-8") if hasattr(raw_stream, "read") else str(raw_stream or "{}")
        parsed = json.loads(raw_body or "{}")

        if response.get("FunctionError"):
            message = parsed.get("errorMessage") or response.get("FunctionError")
            raise RuntimeError(f"Lambda function error: {message}")
        if not isinstance(parsed, dict):
            raise RuntimeError("Unexpected Lambda response payload")
        return parsed

    def _fallback_meta(self, reason: str) -> dict[str, Any]:
        return {
            "provider": "aws",
            "executedOn": "local_fallback",
            "isAws": False,
            "fallbackUsed": True,
            "fallbackReason": reason,
            "functionName": self.function_name or None,
        }

    def score_one(
        self,
        order: dict[str, Any],
        forecast: dict[str, Any] | None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        try:
            body = self._invoke_lambda({"order": order, "forecast": forecast})
            result = body["result"]
            execution = body.get("execution") or {
                "provider": "aws",
                "executedOn": "aws_lambda",
                "isAws": True,
                "fallbackUsed": False,
                "functionName": self.function_name,
            }
            return result, execution
        except Exception as exc:
            reason = f"{type(exc).__name__}: {exc}"
            LOG.warning("aws_lambda_risk_failed fallback=%s reason=%s", self.allow_fallback, reason)
            if not self.allow_fallback:
                raise RuntimeError(f"AWS Lambda risk invocation failed: {reason}") from exc
            return score_order(order, forecast), self._fallback_meta(reason)

    def score_many(
        self,
        items: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        if not items:
            return [], {
                "provider": "aws",
                "executedOn": "aws_lambda",
                "isAws": True,
                "fallbackUsed": False,
                "functionName": self.function_name or None,
            }
        try:
            body = self._invoke_lambda({"items": items})
            results = body["results"]
            execution = body.get("execution") or {
                "provider": "aws",
                "executedOn": "aws_lambda",
                "isAws": True,
                "fallbackUsed": False,
                "functionName": self.function_name,
            }
            return results, execution
        except Exception as exc:
            reason = f"{type(exc).__name__}: {exc}"
            LOG.warning("aws_lambda_risk_batch_failed fallback=%s reason=%s", self.allow_fallback, reason)
            if not self.allow_fallback:
                raise RuntimeError(f"AWS Lambda risk invocation failed: {reason}") from exc
            return score_batch(items), self._fallback_meta(reason)

    def describe(self) -> dict[str, Any]:
        return {
            "provider": "aws",
            "backend": self.mode_label,
            "isAws": True,
            "functionName": self.function_name or None,
            "allowFallback": self.allow_fallback,
        }
