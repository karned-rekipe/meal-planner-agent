from __future__ import annotations

from collections.abc import AsyncIterator
from functools import cache
import os
from pathlib import Path
from typing import Annotated, Any, Callable, cast

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from adapters.input.fastapi.security import (
    auth_bypass_enabled,
    enforce_local_bypass_request,
)
from application.security.tenant_context import (
    TenantContextError,
    build_local_tenant_context,
    select_tenant_context,
)
from arclith.domain.models.tenant import (
    AdapterTenantCoords,
    TenantContext as AdapterTenantContext,
)
from arclith.infrastructure.config import load_config_dir
from domain.models.tenant_context import TenantContext
from domain.models.conversation import InvocationContext
from infrastructure.tenant_context import (
    reset_current_tenant_context,
    set_current_tenant_context,
)
from infrastructure.vault_token import refresh_vault_token_from_file

_CONFIG_PATH = Path(__file__).parents[3] / "config"
_http_bearer = HTTPBearer(auto_error=False)
_DATABASE_FIELD = "meal_planner_agent_db_name"


@cache
def _get_config():
    return load_config_dir(_CONFIG_PATH)


@cache
def _get_header_tenant_resolver():
    from arclith.adapters.output.memory.cache_adapter import MemoryCacheAdapter
    from arclith.adapters.output.vault.tenant_adapter import VaultTenantResolver

    config = _get_config()
    if config.tenant is None:
        raise RuntimeError("config.tenant requis en mode multitenant")
    return VaultTenantResolver(
        adapter_name="mongodb",
        addr=config.tenant.vault_addr,
        mount=config.tenant.vault_mount,
        path_prefix=config.tenant.vault_path_prefix,
        cache=MemoryCacheAdapter(),
        ttl_s=config.cache.tenant_uri_ttl,
    )


def _agent_storage_context(context: AdapterTenantContext) -> AdapterTenantContext:
    mongo = context.get("mongodb")
    if mongo is None:
        raise RuntimeError("Coordonnées MongoDB absentes pour le tenant")
    db_name = mongo.get(_DATABASE_FIELD)
    if not db_name:
        raise RuntimeError(f"Coordonnée {_DATABASE_FIELD} absente pour le tenant")
    params = dict(mongo.params)
    params["db_name"] = db_name
    adapters = dict(context.adapters)
    adapters["mongodb"] = AdapterTenantCoords(params=params)
    return AdapterTenantContext(adapters=adapters)


class _IssuerValidatingDecoder:
    def __init__(self, delegate: Any, issuer: str) -> None:
        self._delegate = delegate
        self._issuer = issuer

    async def decode(self, token: str) -> dict:
        claims = await self._delegate.decode(token)
        if claims.get("iss") != self._issuer:
            raise ValueError("Issuer JWT invalide")
        return claims


@cache
def _get_require_auth_fn() -> Callable:
    from arclith.adapters.input.fastapi.auth import make_require_auth
    from arclith.adapters.input.jwt.decoder import JWTDecoder
    from arclith.adapters.input.license.validator import RoleLicenseValidator
    from arclith.adapters.output.memory.cache_adapter import MemoryCacheAdapter

    config = _get_config()
    keycloak = config.keycloak
    if keycloak is None:
        raise RuntimeError("config.keycloak requis pour require_auth")
    issuer = os.getenv(
        "REKIPE_AUTH_ISSUER_URL",
        f"{keycloak.url.rstrip('/')}/realms/{keycloak.realm}",
    ).rstrip("/")
    jwks_uri = os.getenv(
        "REKIPE_AUTH_JWKS_URI",
        f"{keycloak.url.rstrip('/')}/realms/{keycloak.realm}/protocol/openid-connect/certs",
    )
    decoder = _IssuerValidatingDecoder(
        JWTDecoder(
            jwks_uri=jwks_uri,
            audience=keycloak.audience,
            cache=MemoryCacheAdapter(),
            ttl_s=config.cache.jwks_ttl,
        ),
        issuer,
    )
    license_validator = (
        RoleLicenseValidator(config.license.role) if config.license else None
    )
    return make_require_auth(
        jwt_decoder=cast("JWTDecoder", decoder),
        license_validator=license_validator,
    )


async def require_auth(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_http_bearer)],
) -> dict:
    identity = getattr(request.state, "identity", None)
    if isinstance(identity, dict):
        return identity
    if auth_bypass_enabled():
        enforce_local_bypass_request(request)
        return {"sub": "local-dev", "auth_disabled": True}
    return await _get_require_auth_fn()(credentials)


async def inject_tenant_uri(request: Request) -> None:
    if getattr(request.state, "tenant_context", None) is None:
        raise HTTPException(
            status_code=401,
            detail={
                "code": "authentication_required",
                "message": "Authentification requise",
            },
        )


async def require_writer(request: Request) -> TenantContext:
    context = _request_tenant_context(request)
    if context.roles.isdisjoint({"admin", "member"}):
        raise _forbidden_role(context)
    return context


async def require_admin(request: Request) -> TenantContext:
    context = _request_tenant_context(request)
    if "admin" not in context.roles:
        raise _forbidden_role(context)
    return context


def _request_tenant_context(request: Request) -> TenantContext:
    context = getattr(request.state, "tenant_context", None)
    if not isinstance(context, TenantContext):
        raise HTTPException(
            status_code=401,
            detail={"code": "authentication_required", "message": "Authentification requise"},
        )
    return context


def _forbidden_role(context: TenantContext) -> HTTPException:
    return HTTPException(
        status_code=403,
        detail={
            "code": "forbidden_role",
            "message": "Ce rôle ne peut pas effectuer cette opération",
            "request_id": context.request_id,
        },
    )


async def require_authenticated_request(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_http_bearer)],
) -> AsyncIterator[TenantContext]:
    try:
        if auth_bypass_enabled():
            enforce_local_bypass_request(request)
            tenant_id = _required_local_value("REKIPE_TENANT_ID")
            selected = request.headers.get("X-Rekipe-Tenant-Id")
            if selected and selected != tenant_id:
                raise TenantContextError(
                    "invalid_tenant", "Le tenant actif n'est pas autorisé", 403
                )
            context = build_local_tenant_context(
                tenant_id=tenant_id,
                membership_id=_required_local_value("REKIPE_MEMBERSHIP_ID"),
                request_id=request.headers.get("X-Request-Id"),
            )
            identity = {"sub": "local-dev", "auth_disabled": True}
            storage_tenant_id = _required_local_value("REKIPE_TENANT_URI")
        else:
            identity = await _get_require_auth_fn()(credentials)
            context = select_tenant_context(
                identity,
                request.headers.get("X-Rekipe-Tenant-Id"),
                request.headers.get("X-Request-Id"),
            )
            storage_tenant_id = str(context.tenant_id)
    except TenantContextError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={
                "code": exc.code,
                "message": exc.message,
                "request_id": request.headers.get("X-Request-Id", ""),
            },
        ) from exc

    try:
        refresh_vault_token_from_file()
        resolved = await _get_header_tenant_resolver().resolve(storage_tenant_id)
        from arclith.adapters.context import set_tenant_context

        set_tenant_context(_agent_storage_context(resolved))
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "tenant_storage_unavailable",
                "message": "Le stockage du tenant est indisponible",
                "request_id": context.request_id,
            },
        ) from exc

    request.state.identity = identity
    request.state.tenant_context = context
    token = set_current_tenant_context(context)
    try:
        yield context
    finally:
        reset_current_tenant_context(token)
        from arclith.adapters.context import set_tenant_context

        set_tenant_context(AdapterTenantContext())


def _required_local_value(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} est requis avec le bypass local")
    return value


def build_invocation_context(request: Request, identity: dict) -> InvocationContext:
    context = getattr(request.state, "tenant_context", None)
    if not isinstance(context, TenantContext):
        raise HTTPException(
            status_code=401,
            detail={
                "code": "authentication_required",
                "message": "Authentification requise",
            },
        )
    return InvocationContext(
        user_id=context.user_id,
        tenant_id=str(context.tenant_id),
        membership_id=str(context.membership_id),
        authorization=request.headers.get("Authorization"),
        request_id=context.request_id,
    )
