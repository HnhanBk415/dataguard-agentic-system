"""Server-derived demo identity, HMAC-signed expiring session tokens, and revocation checks."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import Field, StrictInt, field_validator, model_validator

from dataguard.api.schemas import SessionLoginResponse, SessionUserInfo
from dataguard.core.base import StrictModel, canonical_json, utc_now
from dataguard.core.policy_model import Principal, Role
from dataguard.core.settings import AppSettings, load_settings

_DUMMY_SHA256 = "0" * 64
_TOKEN_VERSION = 1


class AuthenticationError(RuntimeError):
    """Raised on invalid credentials, malformed/expired/revoked tokens, or stale authority."""


class AuthorizationError(RuntimeError):
    """Raised when an authenticated principal lacks required role or authority."""


class DemoAccountRecord(StrictModel):
    """Single demo-only account record loaded from backend/configs/demo_accounts.yaml."""

    user_id: str = Field(min_length=1)
    username: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    tenant_id: str = Field(min_length=1)
    roles: list[Role] = Field(min_length=1)
    branch_ids: list[str] = Field(min_length=1)
    permission_version: StrictInt = Field(ge=1)
    password_sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")

    @field_validator("branch_ids")
    @classmethod
    def _validate_unique_branches(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip() for item in value if item.strip()]
        if not cleaned or len(cleaned) != len(set(cleaned)):
            raise ValueError("branch_ids must contain non-empty unique branch identifiers")
        return cleaned

    def to_principal(self) -> Principal:
        return Principal(
            user_id=self.user_id,
            tenant_id=self.tenant_id,
            roles=list(self.roles),
            branch_ids=list(self.branch_ids),
            permission_version=self.permission_version,
        )

    def to_user_info(self) -> SessionUserInfo:
        return SessionUserInfo(
            user_id=self.user_id,
            username=self.username,
            tenant_id=self.tenant_id,
            roles=list(self.roles),
            branch_ids=list(self.branch_ids),
            permission_version=self.permission_version,
        )


class DemoAccountsConfig(StrictModel):
    """Validated local demo-only identity configuration."""

    version: StrictInt = Field(ge=1)
    demo_only: bool
    token_ttl_minutes: StrictInt = Field(default=120, ge=1)
    accounts: list[DemoAccountRecord] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_accounts(self) -> DemoAccountsConfig:
        if not self.demo_only:
            raise ValueError("demo_accounts.yaml must explicitly set demo_only: true")
        user_ids = [acc.user_id for acc in self.accounts]
        usernames = [acc.username for acc in self.accounts]
        if len(user_ids) != len(set(user_ids)):
            raise ValueError("Duplicate user_id entries in demo_accounts.yaml")
        if len(usernames) != len(set(usernames)):
            raise ValueError("Duplicate username entries in demo_accounts.yaml")
        return self


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(encoded: str) -> bytes:
    padding = "=" * ((4 - len(encoded) % 4) % 4)
    try:
        return base64.urlsafe_b64decode((encoded + padding).encode("ascii"))
    except Exception as exc:
        raise AuthenticationError("Malformed session token encoding.") from exc


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


class SessionManager:
    """Issues and verifies HMAC-SHA256 expiring Bearer tokens bound to server identity state."""

    def __init__(self, settings: AppSettings | None = None) -> None:
        self._settings = settings or load_settings()
        self._revoked_jtis: set[str] = set()

    @property
    def settings(self) -> AppSettings:
        return self._settings

    def _secret_bytes(self) -> bytes:
        secret = self._settings.session_secret
        if not secret:
            raise AuthenticationError("Server session signing secret is not configured.")
        return secret.encode("utf-8")

    def load_accounts_config(self) -> DemoAccountsConfig:
        """Load and strictly validate demo_accounts.yaml from configured config_dir."""
        raw = self._settings.load_yaml_config("demo_accounts.yaml")
        if not raw:
            raise AuthenticationError("Demo accounts configuration is unavailable.")
        return DemoAccountsConfig.model_validate(raw)

    def get_account_by_username(self, username: str) -> DemoAccountRecord | None:
        cfg = self.load_accounts_config()
        for account in cfg.accounts:
            if account.username == username:
                return account
        return None

    def get_account_by_user_id(self, user_id: str) -> DemoAccountRecord | None:
        cfg = self.load_accounts_config()
        for account in cfg.accounts:
            if account.user_id == user_id:
                return account
        return None

    def resolve_current_principal(self, user_id: str) -> Principal:
        """Resolve authoritative current server Principal (roles, branches, permission_version)."""
        account = self.get_account_by_user_id(user_id)
        if account is None:
            raise AuthenticationError("Authenticated account is no longer active.")
        return account.to_principal()

    def _sign_segment(self, payload_b64: str) -> str:
        digest = hmac.new(
            self._secret_bytes(),
            payload_b64.encode("ascii"),
            hashlib.sha256,
        ).digest()
        return _b64url_encode(digest)

    def _decode_and_verify_claims(self, token: str) -> dict[str, Any]:
        if not token or token.count(".") != 1:
            raise AuthenticationError("Malformed session token.")
        payload_b64, sig_b64 = token.split(".", 1)
        if not payload_b64 or not sig_b64:
            raise AuthenticationError("Malformed session token.")

        expected_sig = self._sign_segment(payload_b64)
        if not hmac.compare_digest(expected_sig, sig_b64):
            raise AuthenticationError("Invalid session token signature.")

        raw_bytes = _b64url_decode(payload_b64)
        try:
            claims = json.loads(raw_bytes.decode("utf-8"))
        except Exception as exc:
            raise AuthenticationError("Corrupted session token payload.") from exc

        if not isinstance(claims, dict):
            raise AuthenticationError("Invalid session token payload structure.")
        if claims.get("v") != _TOKEN_VERSION:
            raise AuthenticationError("Unsupported session token version.")
        return claims

    def authenticate(
        self,
        username: str,
        password: str,
        *,
        now: datetime | None = None,
    ) -> SessionLoginResponse:
        """Authenticate against server demo_accounts.yaml and issue an expiring signed token."""
        cfg = self.load_accounts_config()
        account = next((acc for acc in cfg.accounts if acc.username == username), None)

        provided_digest = hashlib.sha256(password.encode("utf-8")).hexdigest()
        expected_digest = account.password_sha256.lower() if account is not None else _DUMMY_SHA256
        password_ok = hmac.compare_digest(provided_digest, expected_digest)

        if account is None or not password_ok:
            raise AuthenticationError("Invalid username or password.")

        issued_at = _as_utc(now or utc_now())
        expires_at = issued_at + timedelta(minutes=cfg.token_ttl_minutes)

        claims = {
            "v": _TOKEN_VERSION,
            "jti": uuid.uuid4().hex,
            "sub": account.user_id,
            "username": account.username,
            "tenant_id": account.tenant_id,
            "roles": [role.value for role in account.roles],
            "branch_ids": list(account.branch_ids),
            "pver": account.permission_version,
            "iat": int(issued_at.timestamp()),
            "exp": int(expires_at.timestamp()),
        }
        payload_b64 = _b64url_encode(canonical_json(claims).encode("utf-8"))
        sig_b64 = self._sign_segment(payload_b64)
        access_token = f"{payload_b64}.{sig_b64}"

        return SessionLoginResponse(
            access_token=access_token,
            token_type="bearer",
            expires_at=expires_at,
            user=account.to_user_info(),
        )

    def verify_token(
        self,
        token: str,
        *,
        now: datetime | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> Principal:
        """Verify signature, expiration, revocation, and current server permission_version."""
        claims = self._decode_and_verify_claims(token)

        jti = claims.get("jti")
        user_id = claims.get("sub")
        tenant_id = claims.get("tenant_id")
        pver = claims.get("pver")
        exp = claims.get("exp")
        iat = claims.get("iat")

        if (
            not isinstance(jti, str)
            or not jti
            or not isinstance(user_id, str)
            or not user_id
            or not isinstance(tenant_id, str)
            or not tenant_id
            or not _is_strict_int(pver)
            or not _is_strict_int(exp)
            or not _is_strict_int(iat)
        ):
            raise AuthenticationError("Session token is missing required claims.")

        current_ts = _as_utc(now or utc_now()).timestamp()
        if current_ts >= float(exp):
            raise AuthenticationError("Session token has expired.")

        if jti in self._revoked_jtis:
            raise AuthenticationError("Session token has been revoked.")

        if conn is not None and _table_exists(conn, "revoked_tokens"):
            revoked_row = conn.execute(
                "SELECT 1 FROM revoked_tokens WHERE jti = ?",
                (jti,),
            ).fetchone()
            if revoked_row is not None:
                raise AuthenticationError("Session token has been revoked.")

        account = self.get_account_by_user_id(user_id)
        if account is None or account.tenant_id != tenant_id:
            raise AuthenticationError("Authenticated account is no longer valid.")

        if account.permission_version != pver:
            raise AuthenticationError(
                "Session permission_version is stale; please re-authenticate."
            )

        # Always construct Principal from authoritative server config (never trust client claims).
        return account.to_principal()

    def revoke_token(
        self,
        token_or_jti: str,
        *,
        user_id: str = "unknown",
        reason: str = "",
        conn: sqlite3.Connection | None = None,
        now: datetime | None = None,
        commit: bool = True,
    ) -> str:
        """Revoke a token (by signed token or jti) in memory and optionally in SQLite."""
        resolved_jti = token_or_jti.strip()
        resolved_user = user_id

        if not resolved_jti:
            raise AuthenticationError("Cannot revoke an empty token identifier.")

        if "." in resolved_jti:
            claims = self._decode_and_verify_claims(resolved_jti)
            jti_val = claims.get("jti")
            sub_val = claims.get("sub")
            if not isinstance(jti_val, str) or not jti_val:
                raise AuthenticationError("Session token does not contain a valid jti.")
            resolved_jti = jti_val
            if resolved_user == "unknown" and isinstance(sub_val, str) and sub_val:
                resolved_user = sub_val

        self._revoked_jtis.add(resolved_jti)

        if conn is not None and _table_exists(conn, "revoked_tokens"):
            revoked_at = _as_utc(now or utc_now()).isoformat()
            conn.execute(
                """
                INSERT OR IGNORE INTO revoked_tokens (jti, user_id, revoked_at, reason)
                VALUES (?, ?, ?, ?)
                """,
                (resolved_jti, resolved_user, revoked_at, reason),
            )
            if commit:
                conn.commit()

        return resolved_jti
