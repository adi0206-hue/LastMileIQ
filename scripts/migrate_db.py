"""Run idempotent database schema migrations for LastMileIQ SQLite."""
from __future__ import annotations

import os
import sys
from pathlib import Path

from sqlalchemy import inspect

# These scripts manage the local SQLite database.
os.environ.setdefault("APP_MODE", "local")

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "backend" / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from config import Settings
from db import create_engine_and_session, run_migrations


def main() -> None:
    settings = Settings.from_env()
    engine, _ = create_engine_and_session(settings.database_url)
    applied = run_migrations(engine)
    tables = sorted(inspect(engine).get_table_names())
    print(f"Database ready ({settings.database_url})")
    print(f"Tables: {', '.join(tables)}")
    print(f"Newly applied migrations: {', '.join(applied) if applied else 'none (already up to date)'}")


if __name__ == "__main__":
    main()
