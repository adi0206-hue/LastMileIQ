"""DynamoDB forecast repository (live Open-Meteo rows + simulation overrides, TTL-enabled)."""
from __future__ import annotations

from typing import Any

from repositories.dynamodb_common import DynamoAccess, from_dynamo, to_dynamo
from repositories.interfaces import ForecastRepositoryInterface
from forecast_logic import resolve_effective_forecast


def _resolve(item: dict[str, Any]) -> dict[str, Any] | None:
    d = from_dynamo(item)
    # DynamoDB TTL attribute is `ttl`; stale rows stay readable until AWS purges them.
    return resolve_effective_forecast(
        location_cell=d["locationCell"],
        hour=d["hour"],
        visibility_m=d.get("visibilityM"),
        source=d.get("source"),
        ttl=int(d.get("ttl", 0) or 0),
        fetched_at=d.get("fetchedAt", ""),
        simulated_visibility_m=d.get("simulatedVisibilityM"),
        simulated_at=d.get("simulatedAt"),
    )


class DynamoDBForecastRepository(ForecastRepositoryInterface):
    """Stores forecasts keyed by (locationCell, hour); simulation never overwrites live data."""

    def __init__(
        self,
        table_name: str,
        *,
        region_name: str = "ap-south-1",
        timeout_seconds: float = 5.0,
        access: DynamoAccess | None = None,
    ) -> None:
        if not table_name:
            raise RuntimeError("FORECASTS_TABLE is required for DynamoDB storage")
        self.table_name = table_name
        self.db = access or DynamoAccess(region_name, timeout_seconds)

    def _key(self, cell: str, hour: str) -> dict[str, str]:
        return {"locationCell": cell, "hour": hour}

    def _get(self, cell: str, hour: str) -> dict[str, Any] | None:
        return self.db.table(self.table_name).get_item(Key=self._key(cell, hour), ConsistentRead=True).get("Item")

    def upsert_live_batch(
        self,
        location_cell: str,
        hourly_visibility: dict[str, float],
        fetched_at: str,
        ttl: int,
    ) -> int:
        if not hourly_visibility:
            return 0
        table = self.db.table(self.table_name)
        count = 0
        for hour, visibility in hourly_visibility.items():
            # UpdateItem (not PutItem) so a simulation override on the same row is preserved.
            table.update_item(
                Key=self._key(location_cell, hour),
                UpdateExpression="SET visibilityM = :v, #src = :s, #ttl = :t, fetchedAt = :f",
                ExpressionAttributeNames={"#src": "source", "#ttl": "ttl"},
                ExpressionAttributeValues=to_dynamo({":v": float(visibility), ":s": "live", ":t": int(ttl), ":f": fetched_at}),
            )
            count += 1
        return count

    def set_simulation(
        self,
        location_cell: str,
        hour: str,
        visibility_m: float,
        simulated_at: str,
    ) -> dict[str, Any] | None:
        res = self.db.table(self.table_name).update_item(
            Key=self._key(location_cell, hour),
            UpdateExpression="SET simulatedVisibilityM = :v, simulatedAt = :a",
            ExpressionAttributeValues=to_dynamo({":v": float(visibility_m), ":a": simulated_at}),
            ReturnValues="ALL_NEW",
        )
        return _resolve(res["Attributes"])

    def clear_simulation(self, location_cell: str, hour: str) -> dict[str, Any] | None:
        item = self._get(location_cell, hour)
        if not item:
            return None
        table = self.db.table(self.table_name)
        if item.get("visibilityM") is None:
            table.delete_item(Key=self._key(location_cell, hour))
            return None
        res = table.update_item(
            Key=self._key(location_cell, hour),
            UpdateExpression="REMOVE simulatedVisibilityM, simulatedAt",
            ReturnValues="ALL_NEW",
        )
        return _resolve(res["Attributes"])

    def get_effective(self, location_cell: str, hour: str) -> dict[str, Any] | None:
        item = self._get(location_cell, hour)
        return _resolve(item) if item else None

    def list_forecasts(
        self,
        date_prefix: str | None = None,
        location_cell: str | None = None,
    ) -> list[dict[str, Any]]:
        from boto3.dynamodb.conditions import Attr, Key

        if location_cell:
            condition = Key("locationCell").eq(location_cell)
            if date_prefix:
                condition = condition & Key("hour").begins_with(date_prefix)
            raw = self.db.query_all(self.table_name, KeyConditionExpression=condition)
        elif date_prefix:
            raw = self.db.scan_all(self.table_name, FilterExpression=Attr("hour").begins_with(date_prefix))
        else:
            raw = self.db.scan_all(self.table_name)
        items = [r for r in (_resolve(i) for i in raw) if r is not None]
        items.sort(key=lambda f: (f["hour"], f["locationCell"]))
        return items
