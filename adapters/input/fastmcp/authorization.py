"""OAuth resource-server policy for this agent MCP transport."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from fastmcp.server.auth import AccessToken, JWTVerifier, RemoteAuthProvider
from pydantic import AnyHttpUrl

from arclith.infrastructure.config import load_config_dir

INVOKE_SCOPE = "planning-agent:invoke"
MCP_SCOPES = [INVOKE_SCOPE]
_CONFIG_PATH = Path(__file__).parents[3] / "config"
_TRUE_VALUES = {"1", "true", "yes", "on"}
_CLOCK_SKEW_SECONDS = 30


def _is_auth_disabled() -> bool:
    return os.getenv("REKIPE_AUTH_DISABLED", "").strip().lower() in _TRUE_VALUES


class KeycloakJWTVerifier(JWTVerifier):
    def __init__(self, *, required_role: str | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.required_role = required_role

    async def load_access_token(self, token: str) -> AccessToken | None:
        access_token = await super().load_access_token(token)
        if access_token is None:
            return None
        claims = access_token.claims
        now = int(time.time())
        if not _valid_expiration(claims.get("exp"), now):
            return None
        if not _valid_future_date(claims.get("nbf"), now + _CLOCK_SKEW_SECONDS):
            return None
        if not _valid_future_date(claims.get("iat"), now + _CLOCK_SKEW_SECONDS):
            return None
        if not isinstance(claims.get("sub"), str) or not claims["sub"].strip():
            return None
        realm_access = claims.get("realm_access")
        roles = realm_access.get("roles", []) if isinstance(realm_access, dict) else []
        if self.required_role is not None and self.required_role not in roles:
            return None
        return access_token


def _valid_future_date(value: Any, latest: int) -> bool:
    if value is None:
        return True
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and value <= latest
    )


def _valid_expiration(value: Any, now: int) -> bool:
    return (
        not isinstance(value, bool) and isinstance(value, (int, float)) and value > now
    )


def build_mcp_auth_provider() -> RemoteAuthProvider | None:
    if _is_auth_disabled():
        return None

    config = load_config_dir(_CONFIG_PATH)
    keycloak = config.keycloak
    if keycloak is None:
        raise RuntimeError("config.keycloak requis pour protéger le transport MCP")

    public_base_url = os.getenv(
        "REKIPE_MCP_PUBLIC_BASE_URL", "http://127.0.0.1:8014"
    ).rstrip("/")
    issuer_url = os.getenv(
        "REKIPE_MCP_AUTH_ISSUER_URL",
        f"{keycloak.url.rstrip('/')}/realms/{keycloak.realm}",
    ).rstrip("/")
    jwks_uri = os.getenv(
        "REKIPE_MCP_AUTH_JWKS_URI",
        f"{keycloak.url.rstrip('/')}/realms/{keycloak.realm}/protocol/openid-connect/certs",
    )
    required_role = os.getenv(
        "REKIPE_MCP_AUTH_REQUIRED_ROLE", "rekipe:mcp-access"
    ).strip()
    if not required_role:
        raise RuntimeError("REKIPE_MCP_AUTH_REQUIRED_ROLE ne peut pas être vide")
    resource_url = f"{public_base_url}/mcp"

    verifier = KeycloakJWTVerifier(
        jwks_uri=jwks_uri,
        issuer=issuer_url,
        audience=resource_url,
        algorithm="RS256",
        required_scopes=[INVOKE_SCOPE],
        required_role=required_role,
    )
    return RemoteAuthProvider(
        token_verifier=verifier,
        authorization_servers=[AnyHttpUrl(issuer_url)],
        base_url=public_base_url,
        scopes_supported=MCP_SCOPES,
        resource_name="Rekipe Meal Planner Agent MCP",
    )
