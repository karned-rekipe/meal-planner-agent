from __future__ import annotations

from functools import cache
import os
from pathlib import Path
from typing import Any

import fastmcp
from fastmcp.server.dependencies import get_access_token

from adapters.input.fastapi.security import (
    auth_bypass_enabled,
    enforce_local_bypass_request,
)
from adapters.input.fastmcp.authorization import INVOKE_SCOPE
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
from domain.models.conversation import InvocationContext
from domain.models.tenant_context import TenantContext
from infrastructure.tenant_context import (
    get_current_tenant_context,
    set_current_tenant_context,
)
from infrastructure.vault_token import refresh_vault_token_from_file

_CONFIG_PATH = Path(__file__).parents[3] / "config"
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


def _extract_headers(ctx: fastmcp.Context) -> dict[str, str]:
    try:
        request = getattr(ctx.request_context, "request", None)
        if request is None:
            return {}
        return {key.lower(): value for key, value in request.headers.items()}
    except Exception:
        return {}


async def _logical_tenant_context(
    ctx: fastmcp.Context | None,
) -> tuple[TenantContext, dict[str, Any]]:
    if ctx is None:
        raise PermissionError("401: authentication_required")
    headers = _extract_headers(ctx)
    request_id = headers.get("x-request-id") or _request_id(ctx)
    try:
        if auth_bypass_enabled():
            request = getattr(ctx.request_context, "request", None)
            if request is None:
                raise PermissionError("401: authentication_required")
            enforce_local_bypass_request(request)
            context = build_local_tenant_context(
                tenant_id=_required_local_value("REKIPE_TENANT_ID"),
                membership_id=_required_local_value("REKIPE_MEMBERSHIP_ID"),
                request_id=request_id,
            )
            selected = headers.get("x-rekipe-tenant-id")
            if selected and selected != str(context.tenant_id):
                raise TenantContextError(
                    "invalid_tenant", "Le tenant actif n'est pas autorisé", 403
                )
            identity: dict[str, Any] = {"sub": "local-dev", "auth_disabled": True}
        else:
            token = get_access_token()
            if token is None:
                raise PermissionError("401: authentication_required")
            if INVOKE_SCOPE not in token.scopes:
                raise PermissionError("403: insufficient_scope")
            identity = token.claims
            context = select_tenant_context(
                identity,
                headers.get("x-rekipe-tenant-id"),
                request_id,
            )
    except TenantContextError as exc:
        raise PermissionError(f"{exc.status_code}: {exc.code}") from exc

    await _pin_session(ctx, context)
    return context, identity


async def require_auth_mcp(ctx: fastmcp.Context | None) -> dict[str, Any]:
    _, identity = await _logical_tenant_context(ctx)
    return identity


async def require_writer_mcp(ctx: fastmcp.Context | None) -> dict[str, Any]:
    context, identity = await _logical_tenant_context(ctx)
    if context.roles.isdisjoint({"admin", "member"}):
        raise PermissionError("403: forbidden_role")
    return identity


async def require_admin_mcp(ctx: fastmcp.Context | None) -> dict[str, Any]:
    context, identity = await _logical_tenant_context(ctx)
    if "admin" not in context.roles:
        raise PermissionError("403: forbidden_role")
    return identity


async def inject_tenant_uri(ctx: fastmcp.Context | None) -> TenantContext:
    context, _ = await _logical_tenant_context(ctx)
    storage_tenant_id = (
        _required_local_value("REKIPE_TENANT_URI")
        if auth_bypass_enabled()
        else str(context.tenant_id)
    )
    try:
        refresh_vault_token_from_file()
        resolved = await _get_header_tenant_resolver().resolve(storage_tenant_id)
    except Exception as exc:
        raise PermissionError("503: tenant_storage_unavailable") from exc

    from arclith.adapters.context import set_tenant_context

    set_tenant_context(_agent_storage_context(resolved))
    set_current_tenant_context(context)
    return context


async def _pin_session(ctx: fastmcp.Context, context: TenantContext) -> None:
    binding = {
        "user_id": context.user_id,
        "tenant_id": str(context.tenant_id),
        "membership_id": str(context.membership_id),
    }
    existing = await ctx.get_state("rekipe_tenant_binding")
    if existing is not None and existing != binding:
        raise PermissionError("403: cross_tenant_session_forbidden")
    if existing is None:
        await ctx.set_state("rekipe_tenant_binding", binding)


def _request_id(ctx: fastmcp.Context) -> str | None:
    try:
        return ctx.request_id
    except (AttributeError, RuntimeError):
        return None


def _required_local_value(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} est requis avec le bypass local")
    return value


def build_invocation_context(
    ctx: fastmcp.Context | None,
    identity: dict[str, Any],
) -> InvocationContext:
    context = get_current_tenant_context()
    if context is None:
        raise PermissionError("401: authentication_required")
    headers = _extract_headers(ctx) if ctx is not None else {}
    return InvocationContext(
        user_id=context.user_id,
        tenant_id=str(context.tenant_id),
        membership_id=str(context.membership_id),
        authorization=headers.get("authorization"),
        request_id=context.request_id,
    )
