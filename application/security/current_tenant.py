"""Application-scoped tenant context and auditable AgentRun fields."""

from __future__ import annotations

from contextvars import ContextVar, Token
from typing import TypedDict

from domain.models.tenant_context import TenantContext

_current_tenant_context: ContextVar[TenantContext | None] = ContextVar(
    "current_tenant_context",
    default=None,
)


class TenantTraceFields(TypedDict, total=False):
    tenant_id: str
    membership_id: str
    user_id: str
    request_id: str


def get_current_tenant_context() -> TenantContext | None:
    return _current_tenant_context.get()


def set_current_tenant_context(context: TenantContext) -> Token[TenantContext | None]:
    return _current_tenant_context.set(context)


def reset_current_tenant_context(token: Token[TenantContext | None]) -> None:
    _current_tenant_context.reset(token)


def tenant_trace_fields() -> TenantTraceFields:
    context = get_current_tenant_context()
    if context is None:
        return {}
    return {
        "tenant_id": str(context.tenant_id),
        "membership_id": str(context.membership_id),
        "user_id": context.user_id,
        "request_id": context.request_id,
    }
