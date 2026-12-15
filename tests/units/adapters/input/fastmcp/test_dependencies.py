from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

import pytest

from adapters.input.fastmcp.dependencies import (
    _agent_storage_context,
    _pin_session,
    require_auth_mcp,
    require_writer_mcp,
)
from arclith.domain.models.tenant import AdapterTenantCoords, TenantContext as StorageContext
from domain.models.tenant_context import TenantContext

TENANT_A = UUID("fc880718-cfc4-57e4-b7c5-2ceaad4199af")
TENANT_B = UUID("dc18b14d-54b5-48a5-b865-2ea4f517e22f")
MEMBERSHIP_A = UUID("8ec10692-f31b-5aba-9771-1b9da653c33e")


def _context(
    *,
    tenant_id: UUID = TENANT_A,
    roles: frozenset[str] = frozenset({"member"}),
) -> TenantContext:
    return TenantContext(
        user_id="keycloak-user",
        tenant_id=tenant_id,
        membership_id=MEMBERSHIP_A,
        roles=roles,
        request_id="request-a",
    )


async def test_mcp_requires_a_transport_context() -> None:
    with pytest.raises(PermissionError, match="authentication_required"):
        await require_auth_mcp(None)


async def test_child_cannot_call_writer_tools() -> None:
    with patch(
        "adapters.input.fastmcp.dependencies._logical_tenant_context",
        new=AsyncMock(
            return_value=(_context(roles=frozenset({"child"})), {"sub": "user"})
        ),
    ):
        with pytest.raises(PermissionError, match="forbidden_role"):
            await require_writer_mcp(MagicMock())


async def test_session_binding_rejects_tenant_switch() -> None:
    ctx = MagicMock()
    ctx.get_state = AsyncMock(
        return_value={
            "user_id": "keycloak-user",
            "tenant_id": str(TENANT_A),
            "membership_id": str(MEMBERSHIP_A),
        }
    )
    ctx.set_state = AsyncMock()

    with pytest.raises(PermissionError, match="cross_tenant_session_forbidden"):
        await _pin_session(ctx, _context(tenant_id=TENANT_B))

    ctx.set_state.assert_not_awaited()


async def test_session_binding_is_created_once() -> None:
    ctx = MagicMock()
    ctx.get_state = AsyncMock(return_value=None)
    ctx.set_state = AsyncMock()

    await _pin_session(ctx, _context())

    ctx.set_state.assert_awaited_once_with(
        "rekipe_tenant_binding",
        {
            "user_id": "keycloak-user",
            "tenant_id": str(TENANT_A),
            "membership_id": str(MEMBERSHIP_A),
        },
    )


@pytest.mark.parametrize(
    "storage",
    [
        StorageContext(),
        StorageContext(
            adapters={"mongodb": AdapterTenantCoords(params={"uri": "mongodb://mongo"})}
        ),
    ],
)
def test_agent_storage_rejects_missing_coordinates(storage: StorageContext) -> None:
    with pytest.raises(RuntimeError, match="absente"):
        _agent_storage_context(storage)


def test_agent_storage_uses_its_dedicated_physical_database() -> None:
    source = StorageContext(
        adapters={
            "mongodb": AdapterTenantCoords(
                params={"uri": "mongodb://mongo", "meal_planner_agent_db_name": "tenant_agent"}
            )
        }
    )

    resolved = _agent_storage_context(source)

    assert resolved.get("mongodb").get("db_name") == "tenant_agent"
    assert resolved.get("mongodb").get("uri") == "mongodb://mongo"
