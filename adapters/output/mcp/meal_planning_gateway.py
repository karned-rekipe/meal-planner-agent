from __future__ import annotations

import asyncio
from datetime import date
from typing import Any

from adapters.output.mcp.client import FastMCPToolClient
from domain.models.conversation import InvocationContext
from domain.ports.output.meal_planning import MealPlanning


class FastMCPMealPlanning(MealPlanning):
    def __init__(self, client: FastMCPToolClient) -> None:
        self._client = client

    async def load_context(
        self,
        invocation: InvocationContext,
        *,
        plan_uuid: str | None,
        date_start: date | None,
        date_end: date | None,
    ) -> dict[str, Any]:
        calls = [
            self._client.call(
                "list_meal_plans",
                self._list_arguments(date_start, date_end),
                invocation,
            ),
            self._client.call("get_tenant_preferences", {}, invocation),
            self._client.call("list_household_members", {}, invocation),
            self._client.call("get_household_schedule", {}, invocation),
            self._client.call("list_school_vacation_periods", {}, invocation),
            self._client.call("find_recent_recipe_uuids", {"days": 30}, invocation),
        ]
        calls.extend(self._plan_call(invocation, plan_uuid))
        values = await asyncio.gather(*calls)
        plans_payload = self._mapping_or_empty(values[0])
        return {
            "available_plans": plans_payload.get("data", []),
            "tenant_preferences": values[1] or {},
            "household_members": values[2] or [],
            "household_schedule": values[3] or {},
            "school_vacation_periods": values[4] or [],
            "recent_recipe_uuids": values[5] or [],
            "current_plan": values[6] if plan_uuid else None,
            "tools_called": [
                "list_meal_plans",
                "get_tenant_preferences",
                "list_household_members",
                "get_household_schedule",
                "list_school_vacation_periods",
                "find_recent_recipe_uuids",
                *(["get_meal_plan"] if plan_uuid else []),
            ],
        }

    @staticmethod
    def _list_arguments(date_start: date | None, date_end: date | None) -> dict[str, Any]:
        arguments: dict[str, Any] = {"page": 1, "page_size": 100}
        arguments.update({"date_from": date_start.isoformat()} if date_start else {})
        arguments.update({"date_to": date_end.isoformat()} if date_end else {})
        return arguments

    def _plan_call(
        self,
        invocation: InvocationContext,
        plan_uuid: str | None,
    ) -> list[Any]:
        if not plan_uuid:
            return []
        return [self._client.call("get_meal_plan", {"uuid": plan_uuid}, invocation)]

    @staticmethod
    def _mapping_or_empty(value: Any) -> dict[str, Any]:
        return value if isinstance(value, dict) else {}

    async def get_plan(self, invocation: InvocationContext, plan_uuid: str) -> dict[str, Any] | None:
        result = await self._client.call("get_meal_plan", {"uuid": plan_uuid}, invocation)
        return result if isinstance(result, dict) else None

    async def create_plan(self, invocation: InvocationContext, payload: dict[str, Any]) -> dict[str, Any]:
        result = await self._client.call("create_meal_plan", {"payload": payload}, invocation)
        if not isinstance(result, dict):
            raise RuntimeError("Meal Planner did not return the created plan")
        return result

    async def patch_plan(
        self,
        invocation: InvocationContext,
        *,
        plan_uuid: str,
        expected_version: int,
        operations: list[dict[str, Any]],
    ) -> dict[str, Any]:
        result = await self._client.call(
            "patch_meal_plan_slots",
            {
                "uuid": plan_uuid,
                "expected_version": expected_version,
                "payload": {"operations": operations},
            },
            invocation,
        )
        if not isinstance(result, dict):
            raise RuntimeError("Meal Planner did not return the patched plan")
        return result
