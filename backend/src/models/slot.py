"""Delivery slot capacity ORM model."""
from __future__ import annotations

from sqlalchemy import Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from db import Base


class Slot(Base):
    """Delivery slot capacity and booked count per date/slotStart."""

    __tablename__ = "slots"

    date: Mapped[str] = mapped_column(String(10), primary_key=True)
    slot_start: Mapped[str] = mapped_column(String(5), primary_key=True)
    capacity: Mapped[int] = mapped_column(Integer, nullable=False)
    booked: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
