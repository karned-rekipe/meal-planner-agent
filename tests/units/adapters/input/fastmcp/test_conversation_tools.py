from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import fastmcp
import pytest

from adapters.input.fastmcp.tools.conversation_tools import ConversationMCP
from domain.models.conversation import MealPlanConversationResult


def _data(result):
    if result.structured_content:
        return result.structured_content.get("result", result.structured_content)
    if result.data is not None:
        return result.data
    return json.loads(result.content[0].text)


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
async def client(service):
    app = fastmcp.FastMCP("conversation-test")
    with (
        patch(
            "adapters.input.fastmcp.tools.conversation_tools.require_auth_mcp",
            new=AsyncMock(return_value={"sub": "alice"}),
        ),
        patch(
            "adapters.input.fastmcp.tools.conversation_tools.require_writer_mcp",
            new=AsyncMock(return_value={"sub": "alice"}),
        ),
        patch(
            "adapters.input.fastmcp.tools.conversation_tools.inject_tenant_uri",
            new=AsyncMock(),
        ),
        patch(
            "adapters.input.fastmcp.tools.conversation_tools.build_invocation_context",
            return_value=type("Invocation", (), {"user_id": "alice"})(),
        ),
    ):
        ConversationMCP(service, app)
        async with fastmcp.Client(app) as connected:
            yield connected


async def test_proposal_tool_returns_preview(client, service):
    result = await client.call_tool(
        "plan_meals_conversationally",
        {
            "payload": {
                "conversation_id": "conversation-a",
                "message": "Planifie la semaine",
            }
        },
    )

    assert _data(result)["status"] == "confirmation_required"
    assert service.propose.await_args.kwargs["transport"] == "mcp"


async def test_confirmation_tool_forwards_version(client, service):
    result = await client.call_tool(
        "confirm_meal_plan_proposal",
        {
            "payload": {
                "conversation_id": "conversation-a",
                "proposal_id": "proposal-a",
                "expected_version": 4,
            }
        },
    )

    assert _data(result)["status"] == "applied"
    assert service.confirm.await_args.kwargs["expected_version"] == 4
    assert service.confirm.await_args.kwargs["transport"] == "mcp"


async def test_cancel_tool_calls_only_cancel(client, service):
    result = await client.call_tool(
        "cancel_meal_plan_proposal",
        {
            "payload": {
                "conversation_id": "conversation-a",
                "proposal_id": "proposal-a",
            }
        },
    )

    assert _data(result)["status"] == "cancelled"
    service.cancel.assert_awaited_once()
    service.confirm.assert_not_awaited()
