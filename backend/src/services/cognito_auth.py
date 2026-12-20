"""Amazon Cognito authentication: server-side sign-in, JWT verification via JWKS, and a user directory.

* ``CognitoAuthService.authenticate`` signs in with ``InitiateAuth`` (USER_PASSWORD_AUTH) and returns the
  Cognito **access token** as the bearer token.
* ``verify_token`` validates the RS256 signature against the pool's JWKS, plus ``iss``, ``exp``,
  ``token_use == "access"`` and ``client_id``; the role comes from the ``cognito:groups`` claim.
* ``CognitoUserDirectory`` implements ``UserRepositoryInterface`` on top of Cognito groups so owners can
  list/assign agents without any local user table.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable

from repositories.interfaces import UserRepositoryInterface
from services.interfaces import AuthenticationError, AuthServiceInterface, AuthUser

LOG = logging.getLogger(__name__)

ROLES = ("owner", "agent")


def issuer_for(region: str, user_pool_id: str) -> str:
    return f"https://cognito-idp.{region}.amazonaws.com/{user_pool_id}"


def role_from_groups(groups: Any) -> str | None:
    """Owner wins over agent if a user is (mis)configured in both groups."""
    if isinstance(groups, str):
        groups = [g.strip() for g in groups.strip("[]").replace(",", " ").split() if g.strip()]
    if not isinstance(groups, (list, tuple)):
        return None
    for role in ROLES:
        if role in groups:
            return role
    return None


@dataclass(frozen=True)
class CognitoUser:
    """User record shaped like the SQLite User row used by agent/route services."""

    id: str
    username: str
    display_name: str
    role: str
    is_active: bool = True


class CognitoUserDirectory(UserRepositoryInterface):
    """Looks agents/owners up in Cognito (group membership defines the role)."""

    def __init__(
        self,
        user_pool_id: str,
        *,
        region_name: str = "ap-south-1",
        timeout_seconds: float = 5.0,
        client: Any | None = None,
    ) -> None:
        self.user_pool_id = user_pool_id
        self.region_name = region_name
        self.timeout_seconds = timeout_seconds
        self._client = client

    def _cognito(self) -> Any:
        if self._client is None:
            import boto3
            from botocore.config import Config

            self._client = boto3.client(
                "cognito-idp",
                region_name=self.region_name,
                config=Config(
                    connect_timeout=self.timeout_seconds,
                    read_timeout=self.timeout_seconds,
                    retries={"max_attempts": 3, "mode": "standard"},
                ),
            )
        return self._client

    @staticmethod
    def _attr(attrs: list[dict[str, str]], name: str) -> str | None:
        for a in attrs or []:
            if a.get("Name") == name:
                return a.get("Value")
        return None

    def _from_listing(self, raw: dict[str, Any], role: str | None) -> CognitoUser | None:
        attrs = raw.get("Attributes") or raw.get("UserAttributes") or []
        sub = self._attr(attrs, "sub")
        username = raw.get("Username")
        if not sub or not username or role is None:
            return None
        return CognitoUser(
            id=sub,
            username=username,
            display_name=self._attr(attrs, "name") or username,
            role=role,
            is_active=bool(raw.get("Enabled", True)),
        )

    def _role_of(self, username: str) -> str | None:
        groups = self._cognito().admin_list_groups_for_user(UserPoolId=self.user_pool_id, Username=username)
        return role_from_groups([g["GroupName"] for g in groups.get("Groups", [])])

    def get_by_username(self, username: str) -> CognitoUser | None:
        from botocore.exceptions import ClientError

        try:
            raw = self._cognito().admin_get_user(UserPoolId=self.user_pool_id, Username=username)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "UserNotFoundException":
                return None
            raise
        return self._from_listing(raw, self._role_of(raw["Username"]))

    def get_by_id(self, user_id: str) -> CognitoUser | None:
        resp = self._cognito().list_users(UserPoolId=self.user_pool_id, Filter=f'sub = "{user_id}"', Limit=1)
        users = resp.get("Users", [])
        if not users:
            return None
        return self._from_listing(users[0], self._role_of(users[0]["Username"]))

    def list_by_role(self, role: str) -> list[CognitoUser]:
        if role not in ROLES:
            return []
        out: list[CognitoUser] = []
        token: str | None = None
        while True:
            kwargs: dict[str, Any] = {"UserPoolId": self.user_pool_id, "GroupName": role}
            if token:
                kwargs["NextToken"] = token
            page = self._cognito().list_users_in_group(**kwargs)
            for raw in page.get("Users", []):
                user = self._from_listing(raw, role)
                if user and user.is_active:
                    out.append(user)
            token = page.get("NextToken")
            if not token:
                break
        out.sort(key=lambda u: u.username)
        return out

    def ensure_user(self, username: str, password_hash: str, role: str, display_name: str) -> Any:
        raise NotImplementedError("Users are managed in Amazon Cognito (see scripts/create_cognito_user.py)")


class CognitoAuthService(AuthServiceInterface):
    """Real Amazon Cognito authentication (access-token bearer, groups -> roles)."""

    mode_label = "cognito"
    is_aws = True

    def __init__(
        self,
        *,
        user_pool_id: str,
        app_client_id: str,
        region_name: str = "ap-south-1",
        timeout_seconds: float = 5.0,
        cognito_client: Any | None = None,
        signing_key_resolver: Callable[[str], Any] | None = None,
    ) -> None:
        if not user_pool_id or not app_client_id:
            raise RuntimeError("COGNITO_USER_POOL_ID and COGNITO_APP_CLIENT_ID are required for AUTH_MODE=cognito")
        self.user_pool_id = user_pool_id
        self.app_client_id = app_client_id
        self.region_name = region_name
        self.timeout_seconds = timeout_seconds
        self.issuer = issuer_for(region_name, user_pool_id)
        self._client = cognito_client
        self._resolver = signing_key_resolver
        self._jwk_client: Any | None = None

    def _cognito(self) -> Any:
        if self._client is None:
            import boto3
            from botocore.config import Config

            self._client = boto3.client(
                "cognito-idp",
                region_name=self.region_name,
                config=Config(
                    connect_timeout=self.timeout_seconds,
                    read_timeout=self.timeout_seconds,
                    retries={"max_attempts": 2, "mode": "standard"},
                ),
            )
        return self._client

    def _signing_key(self, token: str) -> Any:
        if self._resolver is not None:
            return self._resolver(token)
        if self._jwk_client is None:
            import jwt

            self._jwk_client = jwt.PyJWKClient(f"{self.issuer}/.well-known/jwks.json", cache_keys=True, lifespan=3600)
        return self._jwk_client.get_signing_key_from_jwt(token).key

    def authenticate(self, username: str, password: str) -> tuple[str, AuthUser]:
        from botocore.exceptions import ClientError

        clean = (username or "").strip()
        if not clean or not password:
            raise AuthenticationError("Username and password are required")
        try:
            resp = self._cognito().initiate_auth(
                ClientId=self.app_client_id,
                AuthFlow="USER_PASSWORD_AUTH",
                AuthParameters={"USERNAME": clean, "PASSWORD": password},
            )
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in {"NotAuthorizedException", "UserNotFoundException", "UserNotConfirmedException"}:
                raise AuthenticationError("Invalid username or password") from exc
            if code == "PasswordResetRequiredException":
                raise AuthenticationError("Password reset required. Ask an administrator to reset your password.") from exc
            LOG.warning("cognito_initiate_auth_failed code=%s", code)
            raise RuntimeError(f"Amazon Cognito sign-in failed ({code or type(exc).__name__})") from exc

        if resp.get("ChallengeName"):
            raise AuthenticationError(
                f"Additional step required ({resp['ChallengeName']}). Set a permanent password via the Cognito console or CLI first."
            )
        token = (resp.get("AuthenticationResult") or {}).get("AccessToken")
        if not token:
            raise AuthenticationError("Amazon Cognito did not return an access token")
        return token, self.verify_token(token)

    def verify_token(self, token: str) -> AuthUser:
        import jwt

        if not token or token.count(".") != 2:
            raise AuthenticationError("Invalid authentication token")
        try:
            claims = jwt.decode(
                token,
                self._signing_key(token),
                algorithms=["RS256"],
                issuer=self.issuer,
                options={"require": ["exp", "iss", "sub"], "verify_aud": False},
            )
        except jwt.ExpiredSignatureError as exc:
            raise AuthenticationError("Session expired. Please sign in again.") from exc
        except jwt.PyJWTError as exc:
            raise AuthenticationError("Invalid authentication token") from exc
        except Exception as exc:  # JWKS fetch failures etc.
            LOG.warning("cognito_jwks_failure %s", type(exc).__name__)
            raise AuthenticationError("Unable to verify authentication token") from exc

        if claims.get("token_use") != "access":
            raise AuthenticationError("Access token required")
        if claims.get("client_id") != self.app_client_id:
            raise AuthenticationError("Token was not issued for this application")
        role = role_from_groups(claims.get("cognito:groups"))
        if role is None:
            raise AuthenticationError("User is not in an 'owner' or 'agent' group")
        username = claims.get("username") or claims["sub"]
        return AuthUser(
            id=claims["sub"],
            username=username,
            display_name=username,
            role=role,
            auth_mode=self.mode_label,
        )

    def logout(self, token: str | None) -> None:
        if not token:
            return
        try:
            self._cognito().global_sign_out(AccessToken=token)
        except Exception as exc:  # noqa: BLE001 - expired/invalid tokens are already signed out
            LOG.info("cognito_global_sign_out_ignored %s", type(exc).__name__)
