"""SQLite + SQLAlchemy engine, declarative Base, session factory, and idempotent migrations."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    """Base declarative class for LastMileIQ ORM models."""


MIGRATIONS: list[tuple[str, str, dict[str, list[tuple[str, str]]]]] = [
    (
        "2026_12_phase1_base",
        "Create core users, orders, slots, order_events, and forecasts tables",
        {},
    ),
    (
        "2026_12_phase2_weather_risk",
        "Add order risk visibility/execution metadata and forecast simulation override columns",
        {
            "orders": [
                ("visibility_m", "FLOAT"),
                ("risk_execution_mode", "VARCHAR(32)"),
            ],
            "forecasts": [
                ("simulated_visibility_m", "FLOAT"),
                ("simulated_at", "VARCHAR(64)"),
            ],
        },
    ),
    (
        "2026_12_phase3_reschedule",
        "Ensure reschedule token hash, expiry, incomplete address, and rescheduled_at columns exist",
        {
            "orders": [
                ("reschedule_token_hash", "VARCHAR(128)"),
                ("token_expiry", "VARCHAR(64)"),
                ("incomplete_address", "BOOLEAN NOT NULL DEFAULT 0"),
                ("rescheduled_at", "VARCHAR(64)"),
            ],
        },
    ),
    (
        "2026_12_phase4_agent_sync",
        "Ensure agent_id assignment column exists for delivery agent offline sync",
        {
            "orders": [
                ("agent_id", "VARCHAR(64)"),
            ],
        },
    ),
    (
        "2026_12_phase5_notifications_idempotency",
        "Create notifications outbox/queue, notification_dlq, and idempotency_keys tables",
        {},
    ),
]


def create_engine_and_session(database_url: str) -> tuple[Any, sessionmaker[Session]]:
    """Create a SQLAlchemy engine and session factory configured for SQLite concurrency."""
    is_sqlite = database_url.startswith("sqlite")
    connect_args = {"check_same_thread": False} if is_sqlite else {}
    engine = create_engine(database_url, connect_args=connect_args, future=True)

    if is_sqlite:
        is_memory = ":memory:" in database_url

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragmas(dbapi_conn, _connection_record):
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            if not is_memory:
                cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
    return engine, session_factory


def run_migrations(engine: Any) -> list[str]:
    """Run idempotent schema migrations and record applied versions in schema_migrations."""
    import models  # noqa: F401 - ensures all ORM tables are registered on Base.metadata

    Base.metadata.create_all(bind=engine)
    applied_now: list[str] = []

    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version VARCHAR(64) PRIMARY KEY, "
                "description VARCHAR(255) NOT NULL, "
                "applied_at VARCHAR(64) NOT NULL)"
            )
        )
        existing_versions = {
            row[0] for row in conn.execute(text("SELECT version FROM schema_migrations")).fetchall()
        }

        inspector = inspect(conn)
        for version, description, table_columns in MIGRATIONS:
            if engine.dialect.name == "sqlite":
                for table_name, columns in table_columns.items():
                    if not inspector.has_table(table_name):
                        continue
                    existing_cols = {col["name"] for col in inspector.get_columns(table_name)}
                    for col_name, col_type in columns:
                        if col_name not in existing_cols:
                            conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_type}"))
            if version not in existing_versions:
                conn.execute(
                    text(
                        "INSERT INTO schema_migrations (version, description, applied_at) "
                        "VALUES (:version, :description, :applied_at)"
                    ),
                    {
                        "version": version,
                        "description": description,
                        "applied_at": datetime.now(timezone.utc).isoformat(),
                    },
                )
                applied_now.append(version)

    return applied_now


def init_db(engine: Any) -> None:
    """Initialize schema and ensure all migrations are applied."""
    run_migrations(engine)
