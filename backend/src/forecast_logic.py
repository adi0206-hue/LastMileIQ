"""Storage-independent forecast resolution shared by the SQLite and DynamoDB repositories."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any


def _expires_at(ttl: int) -> str | None:
    return datetime.fromtimestamp(ttl, tz=timezone.utc).isoformat() if ttl else None


def resolve_effective_forecast(
    *,
    location_cell: str,
    hour: str,
    visibility_m: float | None,
    source: str | None,
    ttl: int,
    fetched_at: str,
    simulated_visibility_m: float | None,
    simulated_at: str | None,
    now_epoch: int | None = None,
) -> dict[str, Any] | None:
    """Resolve the effective forecast, preferring a simulation override while preserving live data."""
    now = int(time.time()) if now_epoch is None else now_epoch
    if simulated_visibility_m is not None:
        return {
            "locationCell": location_cell,
            "hour": hour,
            "visibilityM": simulated_visibility_m,
            "liveVisibilityM": visibility_m,
            "source": "simulated",
            "isSimulated": True,
            "isStale": False,
            "fetchedAt": simulated_at or fetched_at,
            "liveFetchedAt": fetched_at or None,
            "ttl": ttl,
            "expiresAt": _expires_at(ttl),
        }

    if visibility_m is None:
        return None

    is_stale = bool(ttl and now > ttl)
    return {
        "locationCell": location_cell,
        "hour": hour,
        "visibilityM": visibility_m,
        "liveVisibilityM": visibility_m,
        "source": "stale_cache" if is_stale else (source or "live"),
        "isSimulated": False,
        "isStale": is_stale,
        "fetchedAt": fetched_at,
        "liveFetchedAt": fetched_at,
        "ttl": ttl,
        "expiresAt": _expires_at(ttl),
    }
