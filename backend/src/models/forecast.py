"""Weather forecast cache ORM model supporting live Open-Meteo and simulation overrides."""
from __future__ import annotations

from typing import Any

from sqlalchemy import Float, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from db import Base
from forecast_logic import resolve_effective_forecast


class Forecast(Base):
    """Hourly visibility forecast cache keyed by (location_cell, hour)."""

    __tablename__ = "forecasts"

    location_cell: Mapped[str] = mapped_column(String(32), primary_key=True)
    hour: Mapped[str] = mapped_column(String(32), primary_key=True)
    visibility_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    source: Mapped[str] = mapped_column(String(24), nullable=False, default="live")
    ttl: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    fetched_at: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    simulated_visibility_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    simulated_at: Mapped[str | None] = mapped_column(String(64), nullable=True)

    def resolve_effective(self, now_epoch: int | None = None) -> dict[str, Any] | None:
        """Resolve effective forecast, preferring simulation override while preserving live data."""
        return resolve_effective_forecast(
            location_cell=self.location_cell,
            hour=self.hour,
            visibility_m=self.visibility_m,
            source=self.source,
            ttl=self.ttl,
            fetched_at=self.fetched_at,
            simulated_visibility_m=self.simulated_visibility_m,
            simulated_at=self.simulated_at,
            now_epoch=now_epoch,
        )
