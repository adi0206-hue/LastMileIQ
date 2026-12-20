"""Local role-based authentication service (PBKDF2-SHA256 + HMAC-SHA256 bearer tokens)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from uuid import uuid4

from repositories.interfaces import UserRepositoryInterface
from services.interfaces import AuthServiceInterface, AuthenticationError, AuthUser


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode((text + padding).encode("ascii"))


def hash_password(password: str, salt: bytes | None = None) -> str:
    """Hash a password using PBKDF2-HMAC-SHA256 with a random 16-byte salt."""
    salt_bytes = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt_bytes, 200_000)
    return f"pbkdf2_sha256$200000${_b64url_encode(salt_bytes)}${_b64url_encode(digest)}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Constant-time verification of a PBKDF2-HMAC-SHA256 password hash."""
    try:
        scheme, iter_str, salt_b64, digest_b64 = stored_hash.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
        salt_bytes = _b64url_decode(salt_b64)
        expected_digest = _b64url_decode(digest_b64)
    except (ValueError, TypeError):
        return False

    actual_digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt_bytes, iterations)
    return hmac.compare_digest(actual_digest, expected_digest)


class LocalAuthService(AuthServiceInterface):
    """Local role-based authentication backed by SQLite users and HMAC-signed tokens."""

    mode_label = "local"
    is_aws = False

    def __init__(
        self,
        users: UserRepositoryInterface,
        secret: str,
        token_ttl_seconds: int = 43200,
    ) -> None:
        self.users = users
        self._secret = secret.encode("utf-8")
        self.token_ttl_seconds = token_ttl_seconds
        self._revoked_jtis: dict[str, int] = {}

    def ensure_user(self, username: str, password: str, role: str, display_name: str) -> AuthUser:
        """Create a local user if missing and return its AuthUser identity."""
        user = self.users.ensure_user(
            username=username,
            password_hash=hash_password(password),
            role=role,
            display_name=display_name,
        )
        return AuthUser(
            id=user.id,
            username=user.username,
            display_name=user.display_name,
            role=user.role,
            auth_mode=self.mode_label,
        )

    def authenticate(self, username: str, password: str) -> tuple[str, AuthUser]:
        clean_username = (username or "").strip()
        if not clean_username or not password:
            raise AuthenticationError("Username and password are required")

        row = self.users.get_by_username(clean_username)
        if not row or not row.is_active or not verify_password(password, row.password_hash):
            raise AuthenticationError("Invalid username or password")

        user = AuthUser(
            id=row.id,
            username=row.username,
            display_name=row.display_name,
            role=row.role,
            auth_mode=self.mode_label,
        )
        return self._sign_token(user), user

    def _decode_and_verify(self, token: str) -> dict:
        if not token or token.count(".") != 2:
            raise AuthenticationError("Invalid authentication token")
        header_b64, payload_b64, sig_b64 = token.split(".", 2)
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        expected_sig = hmac.new(self._secret, signing_input, hashlib.sha256).digest()
        try:
            provided_sig = _b64url_decode(sig_b64)
        except Exception as exc:
            raise AuthenticationError("Malformed token signature") from exc

        if not hmac.compare_digest(expected_sig, provided_sig):
            raise AuthenticationError("Invalid token signature")

        try:
            payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        except Exception as exc:
            raise AuthenticationError("Malformed token payload") from exc

        now = int(time.time())
        exp = payload.get("exp")
        if not isinstance(exp, int) or exp < now:
            raise AuthenticationError("Session expired. Please sign in again.")

        self._prune_revoked(now)
        jti = payload.get("jti")
        if jti and jti in self._revoked_jtis:
            raise AuthenticationError("Session signed out. Please sign in again.")
        return payload

    def verify_token(self, token: str) -> AuthUser:
        payload = self._decode_and_verify(token)
        role = payload.get("role")
        sub = payload.get("sub")
        username = payload.get("username")
        if not sub or not username or role not in {"owner", "agent"}:
            raise AuthenticationError("Invalid token claims")

        return AuthUser(
            id=sub,
            username=username,
            display_name=payload.get("displayName", username),
            role=role,
            auth_mode=self.mode_label,
        )

    def logout(self, token: str | None) -> None:
        if not token:
            return
        try:
            payload = self._decode_and_verify(token)
        except AuthenticationError:
            return
        jti = payload.get("jti")
        exp = payload.get("exp")
        if isinstance(jti, str) and isinstance(exp, int):
            self._revoked_jtis[jti] = exp

    def _prune_revoked(self, now: int) -> None:
        expired = [k for k, exp in self._revoked_jtis.items() if exp < now]
        for key in expired:
            del self._revoked_jtis[key]

    def _sign_token(self, user: AuthUser) -> str:
        now = int(time.time())
        header = _b64url_encode(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
        payload = _b64url_encode(
            json.dumps(
                {
                    "jti": str(uuid4()),
                    "sub": user.id,
                    "username": user.username,
                    "displayName": user.display_name,
                    "role": user.role,
                    "authMode": self.mode_label,
                    "iat": now,
                    "exp": now + self.token_ttl_seconds,
                },
                separators=(",", ":"),
            ).encode("utf-8")
        )
        signing_input = f"{header}.{payload}".encode("ascii")
        signature = _b64url_encode(hmac.new(self._secret, signing_input, hashlib.sha256).digest())
        return f"{header}.{payload}.{signature}"
