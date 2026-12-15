from uuid import UUID

import pytest

from adapters.input.fastapi.security import (
    api_documentation_kwargs,
    validate_security_mode,
)
from application.security.tenant_context import TenantContextError, select_tenant_context

TENANT_A = "fc880718-cfc4-57e4-b7c5-2ceaad4199af"
TENANT_B = "dc18b14d-54b5-48a5-b865-2ea4f517e22f"
MEMBERSHIP_A = "8ec10692-f31b-5aba-9771-1b9da653c33e"
MEMBERSHIP_B = "d475004e-46df-4c96-b83d-b51d0ec99dc6"


def _claims(*tenant_ids: str, roles: list[str] | None = None) -> dict:
    membership_ids = [MEMBERSHIP_A, MEMBERSHIP_B]
    return {
        "sub": "keycloak-user",
        "scope": "agent:invoke",
        "rekipe_tenants": {
            "schema_version": 1,
            "memberships": [
                {
                    "tenant_id": tenant_id,
                    "membership_id": membership_ids[index],
                    "roles": roles or ["member"],
                    "version": 1,
                }
                for index, tenant_id in enumerate(tenant_ids)
            ],
        },
    }


def test_single_membership_is_selected_without_header() -> None:
    context = select_tenant_context(_claims(TENANT_A), None, "request-a")

    assert context.tenant_id == UUID(TENANT_A)
    assert context.membership_id == UUID(MEMBERSHIP_A)
    assert context.roles == frozenset({"member"})


def test_multiple_memberships_require_an_explicit_tenant() -> None:
    with pytest.raises(TenantContextError) as error:
        select_tenant_context(_claims(TENANT_A, TENANT_B), None, None)

    assert error.value.code == "missing_active_tenant"
    assert error.value.status_code == 400


def test_unknown_selected_tenant_is_forbidden() -> None:
    with pytest.raises(TenantContextError) as error:
        select_tenant_context(_claims(TENANT_A), TENANT_B, None)

    assert error.value.code == "invalid_tenant"
    assert error.value.status_code == 403


def test_missing_versioned_membership_claim_is_rejected() -> None:
    with pytest.raises(TenantContextError) as error:
        select_tenant_context({"sub": "keycloak-user"}, None, None)

    assert error.value.code == "invalid_token"
    assert error.value.status_code == 401


def test_auth_bypass_is_rejected_outside_local(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REKIPE_AUTH_DISABLED", "true")
    monkeypatch.setenv("REKIPE_ENVIRONMENT", "shared")

    with pytest.raises(RuntimeError, match="réservé"):
        validate_security_mode()


def test_api_documentation_is_closed_on_shared_bind() -> None:
    assert api_documentation_kwargs("0.0.0.0") == {
        "docs_url": None,
        "redoc_url": None,
        "openapi_url": None,
    }
