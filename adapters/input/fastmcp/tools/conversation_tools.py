import fastmcp

from adapters.input.fastmcp.dependencies import (
    build_invocation_context,
    inject_tenant_uri,
    require_auth_mcp,
    require_writer_mcp,
)
from adapters.input.schemas.conversation_schema import (
    CancelProposalSchema,
    ConfirmProposalSchema,
    ConversationTurnSchema,
)
from application.services.meal_plan_conversation_service import (
    MealPlanConversationService,
)


class ConversationMCP:
    def __init__(
        self, service: MealPlanConversationService, mcp: fastmcp.FastMCP
    ) -> None:
        self._service = service
        self._register_tools(mcp)

    def _register_tools(self, mcp: fastmcp.FastMCP) -> None:
        service = self._service

        @mcp.tool
        async def plan_meals_conversationally(
            payload: ConversationTurnSchema,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Interpret a natural-language meal-planning request and return a preview; never write."""
            identity = await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            result = await service.propose(
                conversation_id=payload.conversation_id,
                message=payload.message,
                plan_uuid=payload.plan_uuid,
                date_start=payload.date_start,
                date_end=payload.date_end,
                invocation=build_invocation_context(ctx, identity),
                transport="mcp",
            )
            return result.model_dump(mode="json")

        @mcp.tool
        async def confirm_meal_plan_proposal(
            payload: ConfirmProposalSchema,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Apply exactly one displayed proposal after explicit user confirmation; idempotent by proposal ID."""
            identity = await require_writer_mcp(ctx)
            await inject_tenant_uri(ctx)
            result = await service.confirm(
                conversation_id=payload.conversation_id,
                proposal_id=payload.proposal_id,
                expected_version=payload.expected_version,
                invocation=build_invocation_context(ctx, identity),
                transport="mcp",
            )
            return result.model_dump(mode="json")

        @mcp.tool
        async def cancel_meal_plan_proposal(
            payload: CancelProposalSchema,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Cancel a displayed proposal without calling any Meal Planner write tool."""
            identity = await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            result = await service.cancel(
                conversation_id=payload.conversation_id,
                proposal_id=payload.proposal_id,
                invocation=build_invocation_context(ctx, identity),
                transport="mcp",
            )
            return result.model_dump(mode="json")
