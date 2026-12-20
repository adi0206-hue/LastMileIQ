"""Development-only script to seed local demo users (owner-demo and agent-demo)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

# These scripts manage the local SQLite database.
os.environ.setdefault("APP_MODE", "local")

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "backend" / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from config import Settings
from db import create_engine_and_session, init_db
from repositories import SQLiteUserRepository
from services.auth_service import LocalAuthService


def main() -> int:
    settings = Settings.from_env()
    if settings.app_mode != "local" or settings.auth_mode != "local":
        print(
            "Refusing to seed demo users: scripts/seed_demo_users.py is for local development only "
            f"(APP_MODE={settings.app_mode}, AUTH_MODE={settings.auth_mode}).",
            file=sys.stderr,
        )
        return 1

    engine, session_factory = create_engine_and_session(settings.database_url)
    init_db(engine)

    user_repo = SQLiteUserRepository(session_factory)
    auth_service = LocalAuthService(
        users=user_repo,
        secret=settings.auth_secret,
        token_ttl_seconds=settings.auth_token_ttl_seconds,
    )
    owner = auth_service.ensure_user("owner-demo", settings.demo_owner_password, "owner", "Demo Owner")
    agent = auth_service.ensure_user("agent-demo", settings.demo_agent_password, "agent", "Demo Agent")

    print("Development demo users ready:")
    print(f"  - {owner.username} (role={owner.role}, id={owner.id})")
    print(f"  - {agent.username} (role={agent.role}, id={agent.id})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
