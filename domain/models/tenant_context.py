"""Framework-independent authenticated tenant context contract."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

TenantRole = Literal["admin", "member", "child", "guest"]
ActorType = Literal["user", "service"]


@dataclass(frozen=True, slots=True)
class TenantMembership:
    tenant_id: UUID
    membership_id: UUID
    roles: frozenset[str]
    version: int


@dataclass(frozen=True, slots=True)
class TenantContext:
    user_id: str
    tenant_id: UUID
    membership_id: UUID
    roles: frozenset[str]
    request_id: str
    actor_type: ActorType = "user"
    scopes: frozenset[str] = frozenset()
