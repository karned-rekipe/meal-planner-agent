from typing import Annotated

from fastapi import APIRouter, Depends, Request

from adapters.input.fastapi.dependencies import (
    build_invocation_context,
    inject_tenant_uri,
    require_auth,
    require_writer,
)
from adapters.input.schemas.conversation_schema import (
    CancelProposalSchema,
    ConfirmProposalSchema,
    ConversationTurnSchema,
)
from application.services.meal_plan_conversation_service import (
    MealPlanConversationService,
)
from arclith.adapters.input.fastapi.dependencies import get_duration_ms
from arclith.adapters.input.schemas.response_wrapper import (
    ApiResponse,
    ResponseMetadata,
    success_response,
)
from domain.models.conversation import MealPlanConversationResult


class ConversationRouter:
    def __init__(self, service: MealPlanConversationService) -> None:
        self._service = service
        self.router = APIRouter(
            prefix="/v1/agent/meal-plans/conversation",
            tags=["meal-planner-conversation"],
            dependencies=[Depends(inject_tenant_uri)],
        )
        self.router.add_api_route(
            "",
            self.propose,
            methods=["POST"],
            response_model=ApiResponse[MealPlanConversationResult],
            summary="Interpret a natural-language planning request without writing",
        )
        self.router.add_api_route(
            "/confirm",
            self.confirm,
            methods=["POST"],
            response_model=ApiResponse[MealPlanConversationResult],
            summary="Confirm and apply one exact planning proposal",
            dependencies=[Depends(require_writer)],
        )
        self.router.add_api_route(
            "/cancel",
            self.cancel,
            methods=["POST"],
            response_model=ApiResponse[MealPlanConversationResult],
            summary="Cancel one planning proposal without writing",
        )

    async def propose(
        self,
        payload: ConversationTurnSchema,
        request: Request,
        identity: Annotated[dict, Depends(require_auth)],
        duration_ms: Annotated[float, Depends(get_duration_ms)],
    ) -> ApiResponse[MealPlanConversationResult]:
        result = await self._service.propose(
            conversation_id=payload.conversation_id,
            message=payload.message,
            plan_uuid=payload.plan_uuid,
            date_start=payload.date_start,
            date_end=payload.date_end,
            invocation=build_invocation_context(request, identity),
            transport="rest",
        )
        return success_response(
            result, metadata=ResponseMetadata(duration_ms=int(duration_ms))
        )

    async def confirm(
        self,
        payload: ConfirmProposalSchema,
        request: Request,
        identity: Annotated[dict, Depends(require_auth)],
        duration_ms: Annotated[float, Depends(get_duration_ms)],
    ) -> ApiResponse[MealPlanConversationResult]:
        result = await self._service.confirm(
            conversation_id=payload.conversation_id,
            proposal_id=payload.proposal_id,
            expected_version=payload.expected_version,
            invocation=build_invocation_context(request, identity),
            transport="rest",
        )
        return success_response(
            result, metadata=ResponseMetadata(duration_ms=int(duration_ms))
        )

    async def cancel(
        self,
        payload: CancelProposalSchema,
        request: Request,
        identity: Annotated[dict, Depends(require_auth)],
        duration_ms: Annotated[float, Depends(get_duration_ms)],
    ) -> ApiResponse[MealPlanConversationResult]:
        result = await self._service.cancel(
            conversation_id=payload.conversation_id,
            proposal_id=payload.proposal_id,
            invocation=build_invocation_context(request, identity),
            transport="rest",
        )
        return success_response(
            result, metadata=ResponseMetadata(duration_ms=int(duration_ms))
        )
