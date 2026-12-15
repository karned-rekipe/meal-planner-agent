from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import BaseModel

from adapters.output.mcp.client import FastMCPToolClient
from adapters.output.mcp.meal_planning_gateway import FastMCPMealPlanning
from adapters.output.mcp.recipe_catalog_gateway import FastMCPRecipeCatalog
from domain.models.conversation import InvocationContext


class _Payload(BaseModel):
    value: str


class _ClientContext:
    def __init__(self, client) -> None:
        self.client = client

    async def __aenter__(self):
        return self.client

    async def __aexit__(self, *_args) -> None:
        return None


def _invocation() -> InvocationContext:
    return InvocationContext(
        user_id="alice",
        tenant_id="tenant-a",
        authorization="Bearer token",
        request_id="request-1",
    )


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (SimpleNamespace(structured_content={"result": {"ok": True}}, data=None, content=[]), {"ok": True}),
        (SimpleNamespace(structured_content={"ok": True}, data=None, content=[]), {"ok": True}),
        (SimpleNamespace(structured_content=None, data=_Payload(value="x"), content=[]), {"value": "x"}),
        (
            SimpleNamespace(
                structured_content=None,
                data=None,
                content=[SimpleNamespace(text='{"source": "text"}')],
            ),
            {"source": "text"},
        ),
        (SimpleNamespace(structured_content=None, data=None, content=[]), None),
    ],
)
async def test_tool_client_decodes_supported_fastmcp_results(result, expected):
    remote = SimpleNamespace(call_tool=AsyncMock(return_value=result))
    captured: dict = {}

    def transport_factory(url, headers):
        captured.update(url=url, headers=headers)
        return "transport"

    with (
        patch("adapters.output.mcp.client.StreamableHttpTransport", side_effect=transport_factory),
        patch("adapters.output.mcp.client.fastmcp.Client", return_value=_ClientContext(remote)) as client_factory,
    ):
        value = await FastMCPToolClient("http://mcp.test/mcp", 12.0).call(
            "read_tool",
            {"value": 1},
            _invocation(),
        )

    assert value == expected
    assert captured == {
        "url": "http://mcp.test/mcp",
        "headers": {
            "Authorization": "Bearer token",
            "X-Rekipe-Tenant-Id": "tenant-a",
            "X-Request-ID": "request-1",
        },
    }
    client_factory.assert_called_once_with("transport", timeout=12.0)
    remote.call_tool.assert_awaited_once_with("read_tool", {"value": 1}, timeout=12.0)


async def test_tool_client_omits_absent_identity_headers():
    result = SimpleNamespace(structured_content=None, data=None, content=[])
    remote = SimpleNamespace(call_tool=AsyncMock(return_value=result))
    with (
        patch("adapters.output.mcp.client.StreamableHttpTransport", return_value="transport") as transport,
        patch("adapters.output.mcp.client.fastmcp.Client", return_value=_ClientContext(remote)),
    ):
        await FastMCPToolClient("http://mcp.test/mcp").call(
            "read_tool",
            {},
            InvocationContext(user_id="alice"),
        )

    transport.assert_called_once_with("http://mcp.test/mcp", headers={})


async def test_meal_planning_loads_all_context_without_plan():
    client = AsyncMock()
    client.call.side_effect = [
        {"data": [{"uuid": "plan-a"}]},
        {"meal_slots": []},
        [{"uuid": "member-a"}],
        {"monday": []},
        [{"start": "2026-12-20"}],
        ["recipe-old"],
    ]
    gateway = FastMCPMealPlanning(client)

    result = await gateway.load_context(
        _invocation(),
        plan_uuid=None,
        date_start=date(2026, 12, 14),
        date_end=date(2026, 12, 20),
    )

    assert result["available_plans"] == [{"uuid": "plan-a"}]
    assert result["current_plan"] is None
    assert result["recent_recipe_uuids"] == ["recipe-old"]
    assert result["tools_called"] == [
        "list_meal_plans",
        "get_tenant_preferences",
        "list_household_members",
        "get_household_schedule",
        "list_school_vacation_periods",
        "find_recent_recipe_uuids",
    ]
    assert client.call.await_args_list[0].args[1] == {
        "page": 1,
        "page_size": 100,
        "date_from": "2026-12-14",
        "date_to": "2026-12-20",
    }


async def test_meal_planning_loads_named_plan_and_handles_non_mapping_list():
    client = AsyncMock()
    client.call.side_effect = [None, None, None, None, None, None, {"uuid": "plan-a", "version": 2}]

    result = await FastMCPMealPlanning(client).load_context(
        _invocation(),
        plan_uuid="plan-a",
        date_start=None,
        date_end=None,
    )

    assert result["available_plans"] == []
    assert result["tenant_preferences"] == {}
    assert result["household_members"] == []
    assert result["current_plan"] == {"uuid": "plan-a", "version": 2}
    assert result["tools_called"][-1] == "get_meal_plan"


async def test_meal_planning_read_and_writes_use_exact_contracts():
    client = AsyncMock()
    gateway = FastMCPMealPlanning(client)
    client.call.return_value = {"uuid": "plan-a", "version": 1}

    assert await gateway.get_plan(_invocation(), "plan-a") == {"uuid": "plan-a", "version": 1}
    assert await gateway.create_plan(_invocation(), {"name": "Semaine"}) == {
        "uuid": "plan-a",
        "version": 1,
    }
    assert await gateway.patch_plan(
        _invocation(),
        plan_uuid="plan-a",
        expected_version=1,
        operations=[{"op": "set_headcount"}],
    ) == {"uuid": "plan-a", "version": 1}

    assert client.call.await_args_list[0].args[:2] == ("get_meal_plan", {"uuid": "plan-a"})
    assert client.call.await_args_list[1].args[:2] == (
        "create_meal_plan",
        {"payload": {"name": "Semaine"}},
    )
    assert client.call.await_args_list[2].args[:2] == (
        "patch_meal_plan_slots",
        {
            "uuid": "plan-a",
            "expected_version": 1,
            "payload": {"operations": [{"op": "set_headcount"}]},
        },
    )


async def test_meal_planning_rejects_invalid_write_results():
    client = AsyncMock()
    client.call.return_value = []
    gateway = FastMCPMealPlanning(client)

    assert await gateway.get_plan(_invocation(), "missing") is None
    with pytest.raises(RuntimeError, match="created plan"):
        await gateway.create_plan(_invocation(), {})
    with pytest.raises(RuntimeError, match="patched plan"):
        await gateway.patch_plan(
            _invocation(),
            plan_uuid="plan-a",
            expected_version=1,
            operations=[],
        )


async def test_recipe_catalog_maps_hydrated_recipes():
    client = AsyncMock()
    client.call.return_value = [
        {
            "uuid": "recipe-a",
            "name": "Curry vert",
            "description": "Une recette très verte.",
            "servings": 4,
            "version": 3,
            "season_months": {"1": 0, "12": 0.9, "6": 0.5},
            "ingredients": [
                {
                    "ingredient_uuid": "ingredient-a",
                    "name": "Brocoli",
                    "green_score": 8,
                    "quantity": 2,
                    "unit": "x",
                    "season_months": {"6": 1},
                    "main_supplier_uuid": "supplier-a",
                    "rayon": {"name": "Primeur"},
                    "group": {"name": "Légumes"},
                },
                {
                    "ingredient_uuid": "ingredient-b",
                    "name": "Riz",
                    "green_score": 6,
                    "group": {"name": "Épicerie"},
                },
            ],
            "steps": [{"total_time": 10}, {"total_time": 20}, {"total_time": None}],
            "tags": [{"name": "végétarien"}],
            "difficulty": 2,
            "favorite": True,
        },
        {
            "uuid": "recipe-b",
            "name": "Salade",
            "season_months": [5, 6],
            "ingredients": [None],
            "steps": [],
            "tags": [None],
        },
        "ignored",
    ]

    result = await FastMCPRecipeCatalog(client).list_meal_planner_candidates(_invocation())

    assert len(result) == 2
    assert result[0].season_months == (6, 12)
    assert result[0].ingredient_uuids == ("ingredient-a", "ingredient-b")
    assert result[0].groups == ("Légumes", "Épicerie")
    assert result[0].green_score == 7.0
    assert result[0].total_duration_min == 30
    assert result[0].favorite is True
    assert result[0].recipe_snapshot is not None
    assert result[0].recipe_snapshot["title"] == "Curry vert"
    assert result[0].recipe_snapshot["servings_default"] == 4
    assert result[0].recipe_snapshot["recipe_version"] == 3
    assert result[0].recipe_snapshot["ingredients"][0] == {
        "ingredient_uuid": "ingredient-a",
        "name": "Brocoli",
        "quantity": 2.0,
        "unit": "x",
        "season_months": [6],
        "green_score": 8,
        "rayon": "Primeur",
        "group": "Légumes",
        "supplier_uuid": "supplier-a",
    }
    assert result[1].season_months == (5, 6)
    assert result[1].green_score is None
    client.call.assert_awaited_once_with(
        "list_recipes",
        {"meal_planner_eligible": True, "offset": 0, "limit": 200},
        _invocation(),
    )


async def test_recipe_catalog_returns_empty_for_invalid_payload():
    client = AsyncMock()
    client.call.return_value = {"data": []}

    assert await FastMCPRecipeCatalog(client).list_meal_planner_candidates(_invocation()) == ()
