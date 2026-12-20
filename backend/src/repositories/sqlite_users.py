"""SQLite + SQLAlchemy repository for local user accounts."""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from models import User
from repositories.interfaces import UserRepositoryInterface


class SQLiteUserRepository(UserRepositoryInterface):
    """Stores and retrieves local user accounts in SQLite."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self.session_factory = session_factory

    def get_by_id(self, user_id: str) -> User | None:
        with self.session_factory() as session:
            return session.get(User, user_id)

    def get_by_username(self, username: str) -> User | None:
        with self.session_factory() as session:
            return session.scalar(select(User).where(User.username == username))

    def list_by_role(self, role: str) -> list[User]:
        with self.session_factory() as session:
            stmt = select(User).where(User.role == role, User.is_active.is_(True)).order_by(User.username.asc())
            return list(session.scalars(stmt).all())

    def ensure_user(
        self,
        username: str,
        password_hash: str,
        role: str,
        display_name: str,
    ) -> User:
        if role not in {"owner", "agent"}:
            raise ValueError(f"Unsupported role: {role}")
        with self.session_factory() as session, session.begin():
            existing = session.scalar(select(User).where(User.username == username))
            if existing:
                return existing
            user = User(
                id=str(uuid4()),
                username=username,
                password_hash=password_hash,
                role=role,
                display_name=display_name,
                is_active=True,
                created_at=datetime.now(timezone.utc).isoformat(),
            )
            session.add(user)
            return user
