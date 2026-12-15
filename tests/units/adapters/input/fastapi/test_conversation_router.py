from __future__ import annotations

from datetime import date
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from adapters.input.fastapi.dependencies import (
    inject_tenant_uri,
    require_auth,
    require_writer,
)
from adapters.input.fastapi.routers.conversation_router import ConversationRouter
from domain.models.conversation import InvocationContext, MealPlanConversationResult


@pytest.fixture
def service():
    service = AsyncMock()
    service.propose.return_value = MealPlanConversationResult(
        status="confirmation_required",
        conversation_id="conversation-a",
        proposal_id="proposal-a",
        message="Confirmez",
    )
    service.confirm.return_value = MealPlanConversationResult(
        status="applied",
        conversation_id="conversation-a",
        proposal_id="proposal-a",
        message="Appliqué",
    )
    service.cancel.return_value = MealPlanConversationResult(
        status="cancelled",
        conversation_id="conversation-a",
        proposal_id="proposal-a",
        message="Annulé",
    )
    return service


@pytest.fixture
def app(service, monkeypatch):
    def build_test_invocation(request, identity):
        return InvocationContext(
            user_id=identity.get("preferred_username", identity["sub"]),
            tenant_id=request.headers.get("X-Rekipe-Tenant-Id", "tenant-a"),
            membership_id="membership-a",
            authorization=request.headers.get("Authorization"),
            request_id=request.headers.get("X-Request-ID", "request-a"),
        )

    monkeypatch.setattr(
        "adapters.input.fastapi.routers.conversation_router.build_invocation_context",
        build_test_invocation,
    )
    application = FastAPI()
    application.include_router(ConversationRouter(service).router)
    application.dependency_overrides[inject_tenant_uri] = lambda: None
    application.dependency_overrides[require_auth] = lambda: {
        "sub": "user-sub",
        "preferred_username": "alice",
    }
    application.dependency_overrides[require_writer] = lambda: None
    return application


@pytest.fixture
async def client(app):
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as http:
        yield http


async def test_propose_route_propagates_identity_and_period(client, service):
    response = await client.post(
        "/v1/agent/meal-plans/conversation",
        headers={
            "Authorization": "Bearer token",
            "X-Rekipe-Tenant-Id": "tenant-a",
            "X-Request-ID": "request-a",
        },
        json={
            "conversation_id": "conversation-a",
            "message": "Planifie la semaine",
            "date_start": "2026-12-14",
            "date_end": "2026-12-20",
        },
    )

    assert response.status_code == 200
    assert response.json()["data"]["status"] == "confirmation_required"
    kwargs = service.propose.await_args.kwargs
    assert kwargs["transport"] == "rest"
    assert kwargs["date_start"] == date(2026, 12, 14)
    assert kwargs["invocation"].user_id == "alice"
    assert kwargs["invocation"].tenant_id == "tenant-a"
    assert kwargs["invocation"].authorization == "Bearer token"
    assert kwargs["invocation"].request_id == "request-a"


async def test_confirm_route_forwards_expected_version(client, service):
    response = await client.post(
        "/v1/agent/meal-plans/conversation/confirm",
        json={
            "conversation_id": "conversation-a",
            "proposal_id": "proposal-a",
            "expected_version": 3,
        },
    )

    assert response.status_code == 200
    assert response.json()["data"]["status"] == "applied"
    assert service.confirm.await_args.kwargs["expected_version"] == 3
    assert service.confirm.await_args.kwargs["transport"] == "rest"


async def test_cancel_route_never_calls_confirmation(client, service):
    response = await client.post(
        "/v1/agent/meal-plans/conversation/cancel",
        json={"conversation_id": "conversation-a", "proposal_id": "proposal-a"},
    )

    assert response.status_code == 200
    assert response.json()["data"]["status"] == "cancelled"
    service.cancel.assert_awaited_once()
    service.confirm.assert_not_awaited()


@pytest.mark.parametrize(
    "payload",
    [
        {"conversation_id": "", "message": "message"},
        {"conversation_id": "conversation-a", "message": ""},
        {
            "conversation_id": "conversation-a",
            "message": "message",
            "date_start": "2026-12-20",
            "date_end": "2026-12-14",
        },
        {
            "conversation_id": "conversation-a",
            "message": "message",
            "date_start": "2026-12-01",
            "date_end": "2027-01-01",
        },
    ],
)
async def test_propose_route_validates_payload(client, payload):
    response = await client.post("/v1/agent/meal-plans/conversation", json=payload)

    assert response.status_code == 422
