"""Initialize the local SQLite database schema for LastMileIQ."""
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
from db import create_engine_and_session, init_db


def main() -> None:
    settings = Settings.from_env()
    engine, _ = create_engine_and_session(settings.database_url)
    init_db(engine)
    tables = sorted(inspect(engine).get_table_names())
    print(f"Initialized database ({settings.database_url}) with tables: {', '.join(tables)}")


if __name__ == "__main__":
    main()
