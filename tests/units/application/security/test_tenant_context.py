from uuid import UUID

import pytest

from application.security.current_tenant import (
    reset_current_tenant_context,
    set_current_tenant_context,
    tenant_trace_fields,
)
from application.security.tenant_context import (
    TenantContextError,
    build_local_tenant_context,
    select_tenant_context,
)

TENANT_A = "4e58bb19-ae45-41c4-a919-bb0671806637"
TENANT_B = "92af819d-b30a-40b5-926c-c746fe2c5948"
MEMBERSHIP_A = "67857a13-35ef-4bb7-856d-b64f455ad435"
MEMBERSHIP_B = "63cb8b55-3c72-4bdb-b7bc-7b6ac8a7b49e"


def _membership(
    tenant_id: str = TENANT_A,
    membership_id: str = MEMBERSHIP_A,
    roles: object = None,
    version: object = 1,
) -> dict[str, object]:
    return {
        "tenant_id": tenant_id,
        "membership_id": membership_id,
        "roles": ["member"] if roles is None else roles,
        "version": version,
    }


def _claims(*memberships: object) -> dict[str, object]:
    return {
        "sub": "keycloak-user",
        "scope": "openid agent:invoke",
        "rekipe_tenants": {"schema_version": 1, "memberships": list(memberships)},
    }


def test_selects_single_and_multi_tenant_memberships() -> None:
    single = select_tenant_context(_claims(_membership()), None, "request-1")
    assert single.tenant_id == UUID(TENANT_A)
    assert single.scopes == frozenset({"openid", "agent:invoke"})

    claims = _claims(
        _membership(roles=["admin"]),
        _membership(TENANT_B, MEMBERSHIP_B, ["guest"]),
    )
    selected = select_tenant_context(claims, TENANT_B, None)
    assert selected.tenant_id == UUID(TENANT_B)
    assert selected.roles == frozenset({"guest"})


def test_multi_tenant_user_requires_an_explicit_selection() -> None:
    with pytest.raises(TenantContextError) as exc_info:
        select_tenant_context(
            _claims(_membership(), _membership(TENANT_B, MEMBERSHIP_B)),
            None,
            None,
        )
    assert (exc_info.value.code, exc_info.value.status_code) == (
        "missing_active_tenant",
        400,
    )


@pytest.mark.parametrize("selected", [TENANT_B, "not-a-uuid"])
def test_rejects_tenant_substitution(selected: str) -> None:
    with pytest.raises(TenantContextError) as exc_info:
        select_tenant_context(_claims(_membership()), selected, None)
    assert (exc_info.value.code, exc_info.value.status_code) == ("invalid_tenant", 403)


@pytest.mark.parametrize(
    "claim",
    [
        None,
        {"schema_version": 2, "memberships": []},
        {"schema_version": 1, "memberships": []},
        {"schema_version": 1, "memberships": ["invalid"]},
        {"schema_version": 1, "memberships": [_membership(roles=[])]},
        {"schema_version": 1, "memberships": [_membership(roles=[1])]},
        {"schema_version": 1, "memberships": [_membership(roles=["read_only"])]},
        {"schema_version": 1, "memberships": [_membership(roles=["member", "member"])]},
        {"schema_version": 1, "memberships": [_membership(version=True)]},
        {"schema_version": 1, "memberships": [_membership(version=0)]},
        {
            "schema_version": 1,
            "memberships": [_membership(), _membership(membership_id=MEMBERSHIP_B)],
        },
        {
            "schema_version": 1,
            "memberships": [_membership(tenant_id=f"{{{TENANT_A}}}")],
        },
    ],
)
def test_rejects_invalid_or_ambiguous_claims(claim: object) -> None:
    with pytest.raises(TenantContextError) as exc_info:
        select_tenant_context(
            {"sub": "user", "rekipe_tenants": claim},
            TENANT_A,
            None,
        )
    assert (exc_info.value.code, exc_info.value.status_code) == ("invalid_token", 401)


@pytest.mark.parametrize("subject", [None, "", "   "])
def test_rejects_missing_subject(subject: object) -> None:
    with pytest.raises(TenantContextError):
        select_tenant_context(
            {"sub": subject, "rekipe_tenants": _claims(_membership())["rekipe_tenants"]},
            TENANT_A,
            None,
        )


def test_local_context_and_trace_fields_are_canonical() -> None:
    context = build_local_tenant_context(
        tenant_id=TENANT_A,
        membership_id=MEMBERSHIP_A,
        request_id="invalid request id",
    )
    assert context.user_id == "local-dev"
    assert context.request_id != "invalid request id"

    token = set_current_tenant_context(context)
    try:
        assert tenant_trace_fields() == {
            "tenant_id": TENANT_A,
            "membership_id": MEMBERSHIP_A,
            "user_id": "local-dev",
            "request_id": context.request_id,
        }
    finally:
        reset_current_tenant_context(token)
    assert tenant_trace_fields() == {}
