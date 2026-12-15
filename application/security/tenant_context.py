"""Validate the versioned Keycloak membership claim and select a tenant."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID, uuid4

from domain.models.tenant_context import TenantContext, TenantMembership

ALLOWED_TENANT_ROLES = frozenset({"admin", "member", "child", "guest"})


class TenantContextError(ValueError):
    def __init__(self, code: str, message: str, status_code: int) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def select_tenant_context(
    claims: Mapping[str, Any],
    selected_tenant_id: str | None,
    request_id: str | None,
) -> TenantContext:
    user_id = claims.get("sub")
    if not isinstance(user_id, str) or not user_id.strip():
        raise _invalid_token("Le subject Keycloak est absent")
    memberships = _parse_memberships(claims.get("rekipe_tenants"))
    selected = _select_membership(memberships, selected_tenant_id)
    scopes = claims.get("scope", "")
    return TenantContext(
        user_id=user_id,
        tenant_id=selected.tenant_id,
        membership_id=selected.membership_id,
        roles=selected.roles,
        request_id=_normalize_request_id(request_id),
        scopes=frozenset(scopes.split()) if isinstance(scopes, str) else frozenset(),
    )


def build_local_tenant_context(
    *,
    tenant_id: str,
    membership_id: str,
    request_id: str | None,
) -> TenantContext:
    return TenantContext(
        user_id="local-dev",
        tenant_id=_parse_uuid(tenant_id, "tenant_id"),
        membership_id=_parse_uuid(membership_id, "membership_id"),
        roles=frozenset({"admin"}),
        request_id=_normalize_request_id(request_id),
    )


def _parse_memberships(raw_claim: Any) -> tuple[TenantMembership, ...]:
    raw_memberships = _membership_items(raw_claim)
    memberships: list[TenantMembership] = []
    seen_tenants: set[UUID] = set()
    for raw in raw_memberships:
        membership = _parse_membership(raw)
        _register_tenant(membership.tenant_id, seen_tenants)
        memberships.append(membership)
    return tuple(memberships)


def _membership_items(raw_claim: Any) -> list[Any]:
    if not isinstance(raw_claim, Mapping) or raw_claim.get("schema_version") != 1:
        raise _invalid_token("Le claim rekipe_tenants est absent ou incompatible")
    items = raw_claim.get("memberships")
    if not isinstance(items, list) or not items:
        raise _invalid_token("Aucun membership tenant actif")
    return items


def _parse_membership(raw: Any) -> TenantMembership:
    if not isinstance(raw, Mapping):
        raise _invalid_token("Un membership tenant est invalide")
    return TenantMembership(
        _parse_uuid(raw.get("tenant_id"), "tenant_id"),
        _parse_uuid(raw.get("membership_id"), "membership_id"),
        _parse_roles(raw.get("roles")),
        _parse_version(raw.get("version")),
    )


def _parse_roles(raw_roles: Any) -> frozenset[str]:
    if not isinstance(raw_roles, list) or not raw_roles:
        raise _invalid_token("Les rôles du membership sont invalides")
    if not all(isinstance(role, str) for role in raw_roles):
        raise _invalid_token("Les rôles du membership sont invalides")
    roles = frozenset(raw_roles)
    if len(roles) != len(raw_roles) or not roles.issubset(ALLOWED_TENANT_ROLES):
        raise _invalid_token("Les rôles du membership sont inconnus ou dupliqués")
    return roles


def _parse_version(raw_version: Any) -> int:
    if (
        isinstance(raw_version, bool)
        or not isinstance(raw_version, int)
        or raw_version < 1
    ):
        raise _invalid_token("La version du membership est invalide")
    return raw_version


def _register_tenant(tenant_id: UUID, seen_tenants: set[UUID]) -> None:
    if tenant_id in seen_tenants:
        raise _invalid_token("Un tenant apparaît plusieurs fois dans le claim")
    seen_tenants.add(tenant_id)


def _select_membership(
    memberships: tuple[TenantMembership, ...],
    selected_tenant_id: str | None,
) -> TenantMembership:
    if selected_tenant_id is None or not selected_tenant_id.strip():
        if len(memberships) == 1:
            return memberships[0]
        raise TenantContextError(
            "missing_active_tenant",
            "Un tenant actif doit être sélectionné",
            400,
        )
    try:
        selected_uuid = _parse_uuid(selected_tenant_id, "X-Rekipe-Tenant-Id")
    except TenantContextError as exc:
        raise TenantContextError(
            "invalid_tenant", "Le tenant actif n'est pas autorisé", 403
        ) from exc
    for membership in memberships:
        if membership.tenant_id == selected_uuid:
            return membership
    raise TenantContextError(
        "invalid_tenant", "Le tenant actif n'est pas autorisé", 403
    )


def _parse_uuid(value: Any, field: str) -> UUID:
    if not isinstance(value, str):
        raise _invalid_token(f"{field} doit être un UUID")
    try:
        parsed = UUID(value)
    except ValueError as exc:
        raise _invalid_token(f"{field} doit être un UUID") from exc
    if str(parsed) != value.lower():
        raise _invalid_token(f"{field} doit être un UUID canonique")
    return parsed


def _normalize_request_id(value: str | None) -> str:
    if value is not None:
        candidate = value.strip()
        if (
            candidate
            and len(candidate) <= 128
            and all(char.isalnum() or char in "-_.:" for char in candidate)
        ):
            return candidate
    return str(uuid4())


def _invalid_token(message: str) -> TenantContextError:
    return TenantContextError("invalid_token", message, 401)
