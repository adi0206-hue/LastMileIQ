"""SQLite + SQLAlchemy repository for hourly weather forecasts and simulation overrides."""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, sessionmaker

from models import Forecast
from repositories.interfaces import ForecastRepositoryInterface


class SQLiteForecastRepository(ForecastRepositoryInterface):
    """Stores Open-Meteo hourly visibility forecasts separately from simulation overrides."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self.session_factory = session_factory

    def upsert_live_batch(
        self,
        location_cell: str,
        hourly_visibility: dict[str, float],
        fetched_at: str,
        ttl: int,
    ) -> int:
        if not hourly_visibility:
            return 0
        count = 0
        with self.session_factory() as session, session.begin():
            for hour, visibility_m in hourly_visibility.items():
                stmt = sqlite_insert(Forecast).values(
                    location_cell=location_cell,
                    hour=hour,
                    visibility_m=float(visibility_m),
                    source="live",
                    ttl=ttl,
                    fetched_at=fetched_at,
                )
                stmt = stmt.on_conflict_do_update(
                    index_elements=["location_cell", "hour"],
                    set_={
                        "visibility_m": float(visibility_m),
                        "source": "live",
                        "ttl": ttl,
                        "fetched_at": fetched_at,
                    },
                )
                session.execute(stmt)
                count += 1
        return count

    def set_simulation(
        self,
        location_cell: str,
        hour: str,
        visibility_m: float,
        simulated_at: str,
    ) -> dict[str, Any] | None:
        with self.session_factory() as session, session.begin():
            stmt = sqlite_insert(Forecast).values(
                location_cell=location_cell,
                hour=hour,
                visibility_m=None,
                source="live",
                ttl=0,
                fetched_at="",
                simulated_visibility_m=float(visibility_m),
                simulated_at=simulated_at,
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=["location_cell", "hour"],
                set_={
                    "simulated_visibility_m": float(visibility_m),
                    "simulated_at": simulated_at,
                },
            )
            session.execute(stmt)
            row = session.get(Forecast, {"location_cell": location_cell, "hour": hour})
            return row.resolve_effective() if row else None

    def clear_simulation(self, location_cell: str, hour: str) -> dict[str, Any] | None:
        with self.session_factory() as session, session.begin():
            row = session.get(Forecast, {"location_cell": location_cell, "hour": hour})
            if not row:
                return None
            row.simulated_visibility_m = None
            row.simulated_at = None
            if row.visibility_m is None:
                session.delete(row)
                return None
            return row.resolve_effective()

    def get_effective(self, location_cell: str, hour: str) -> dict[str, Any] | None:
        with self.session_factory() as session:
            row = session.get(Forecast, {"location_cell": location_cell, "hour": hour})
            return row.resolve_effective() if row else None

    def list_forecasts(
        self,
        date_prefix: str | None = None,
        location_cell: str | None = None,
    ) -> list[dict[str, Any]]:
        with self.session_factory() as session:
            stmt = select(Forecast)
            if date_prefix:
                stmt = stmt.where(Forecast.hour.startswith(date_prefix))
            if location_cell:
                stmt = stmt.where(Forecast.location_cell == location_cell)
            stmt = stmt.order_by(Forecast.hour.asc(), Forecast.location_cell.asc())
            items: list[dict[str, Any]] = []
            for row in session.scalars(stmt).all():
                resolved = row.resolve_effective()
                if resolved is not None:
                    items.append(resolved)
            return items
