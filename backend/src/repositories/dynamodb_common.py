"""Shared DynamoDB helpers: lazy boto3 clients, type conversion, update-expression building.

boto3 is imported lazily so local (SQLite) mode never touches AWS libraries.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Iterable, Iterator

CANCELLED = "TransactionCanceledException"
CONDITION_FAILED = "ConditionalCheckFailedException"


def to_dynamo(value: Any) -> Any:
    """Convert Python values to DynamoDB-safe ones (float -> Decimal, drop None dict values)."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, dict):
        return {k: to_dynamo(v) for k, v in value.items() if v is not None}
    if isinstance(value, (list, tuple)):
        return [to_dynamo(v) for v in value]
    return value


def from_dynamo(value: Any) -> Any:
    """Convert DynamoDB values to JSON-native Python values (Decimal -> int/float)."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: from_dynamo(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [from_dynamo(v) for v in value]
    return value


def dec(value: float | int | str) -> Decimal:
    """Build a Decimal from a float without binary floating point artefacts."""
    return Decimal(str(value))


def build_update(
    changes: dict[str, Any],
    *,
    remove: Iterable[str] = (),
    prefix: str = "u",
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """Build (UpdateExpression, names, python-values) from a change map.

    ``None`` values become REMOVE clauses so no NULL-typed attributes are ever written.
    Every attribute is aliased so reserved words (``date``, ``status``...) are safe.
    """
    names: dict[str, str] = {}
    values: dict[str, Any] = {}
    sets: list[str] = []
    removes: list[str] = []
    for index, (attr, val) in enumerate(changes.items()):
        alias = f"#{prefix}{index}"
        names[alias] = attr
        if val is None:
            removes.append(alias)
        else:
            placeholder = f":{prefix}{index}"
            values[placeholder] = to_dynamo(val)
            sets.append(f"{alias} = {placeholder}")
    for index, attr in enumerate(remove):
        alias = f"#{prefix}r{index}"
        names[alias] = attr
        removes.append(alias)
    parts: list[str] = []
    if sets:
        parts.append("SET " + ", ".join(sets))
    if removes:
        parts.append("REMOVE " + ", ".join(removes))
    return " ".join(parts), names, values


class DynamoAccess:
    """Lazily creates the boto3 DynamoDB resource/client for one region."""

    def __init__(
        self,
        region_name: str,
        timeout_seconds: float = 5.0,
        *,
        resource: Any | None = None,
        client: Any | None = None,
    ) -> None:
        self.region_name = region_name
        self.timeout_seconds = timeout_seconds
        self._resource = resource
        self._client = client
        self._serializer: Any | None = None

    def _config(self) -> Any:
        from botocore.config import Config

        return Config(
            region_name=self.region_name,
            connect_timeout=self.timeout_seconds,
            read_timeout=self.timeout_seconds,
            retries={"max_attempts": 3, "mode": "standard"},
        )

    @property
    def resource(self) -> Any:
        if self._resource is None:
            import boto3

            self._resource = boto3.resource("dynamodb", region_name=self.region_name, config=self._config())
        return self._resource

    @property
    def client(self) -> Any:
        if self._client is None:
            import boto3

            self._client = boto3.client("dynamodb", region_name=self.region_name, config=self._config())
        return self._client

    def table(self, name: str) -> Any:
        return self.resource.Table(name)

    def ser(self, values: dict[str, Any]) -> dict[str, Any]:
        """Serialize a python dict into low-level DynamoDB AttributeValue maps."""
        if self._serializer is None:
            from boto3.dynamodb.types import TypeSerializer

            self._serializer = TypeSerializer()
        return {k: self._serializer.serialize(to_dynamo(v)) for k, v in values.items() if v is not None}

    def transact(self, items: list[dict[str, Any]]) -> None:
        self.client.transact_write_items(TransactItems=items)

    def query_all(self, table_name: str, **kwargs: Any) -> list[dict[str, Any]]:
        """Run a Query across all pages and return every raw item."""
        table = self.table(table_name)
        items: list[dict[str, Any]] = []
        params = dict(kwargs)
        while True:
            page = table.query(**params)
            items.extend(page.get("Items", []))
            last_key = page.get("LastEvaluatedKey")
            if not last_key:
                return items
            params["ExclusiveStartKey"] = last_key

    def scan_all(self, table_name: str, **kwargs: Any) -> list[dict[str, Any]]:
        table = self.table(table_name)
        items: list[dict[str, Any]] = []
        params = dict(kwargs)
        while True:
            page = table.scan(**params)
            items.extend(page.get("Items", []))
            last_key = page.get("LastEvaluatedKey")
            if not last_key:
                return items
            params["ExclusiveStartKey"] = last_key


def cancellation_codes(exc: Exception) -> list[str]:
    """Return per-item cancellation codes from a TransactionCanceledException."""
    reasons = getattr(exc, "response", {}).get("CancellationReasons", []) or []
    return [str(reason.get("Code", "None")) for reason in reasons]


def error_code(exc: Exception) -> str:
    return str(getattr(exc, "response", {}).get("Error", {}).get("Code", ""))


def chunked(seq: list[Any], size: int) -> Iterator[list[Any]]:
    for start in range(0, len(seq), size):
        yield seq[start : start + size]
