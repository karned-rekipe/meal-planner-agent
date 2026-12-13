from abc import ABC, abstractmethod
from datetime import date
from typing import Any

from domain.models.conversation import InvocationContext


class MealPlanning(ABC):
    @abstractmethod
    async def load_context(
        self,
        invocation: InvocationContext,
        *,
        plan_uuid: str | None,
        date_start: date | None,
        date_end: date | None,
    ) -> dict[str, Any]:
        """Read plans, preferences, attendance configuration and recent history."""

    @abstractmethod
    async def get_plan(self, invocation: InvocationContext, plan_uuid: str) -> dict[str, Any] | None:
        """Read one plan after proposal or mutation."""

    @abstractmethod
    async def create_plan(self, invocation: InvocationContext, payload: dict[str, Any]) -> dict[str, Any]:
        """Create a draft plan through the owning Meal Planner MCP."""

    @abstractmethod
    async def patch_plan(
        self,
        invocation: InvocationContext,
        *,
        plan_uuid: str,
        expected_version: int,
        operations: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Apply slot operations atomically through the owning Meal Planner MCP."""
