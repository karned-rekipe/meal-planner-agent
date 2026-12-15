from adapters.input.fastapi.routers import (
    AdminRouter,
    AgentRunRouter,
    ConversationRouter,
    PlannerAgentRouter,
)
from adapters.input.fastapi.dependencies import require_authenticated_request
from arclith import Arclith
from fastapi import Depends, FastAPI
from infrastructure.containers.agent_run_container import build_agent_run_service
from infrastructure.containers.planner_agent_container import (
    build_planner_agent_service,
)
from infrastructure.containers.conversation_container import build_conversation_service
from application.services.planner_execution_recorder import PlannerExecutionRecorder
from infrastructure.purge_registry import purge_registry


def register_routers(app: FastAPI, arclith: Arclith) -> None:
    protected = [Depends(require_authenticated_request)]
    service, logger = build_agent_run_service(arclith)
    planner_agent_service, planner_agent_logger = build_planner_agent_service(arclith)
    conversation_service = build_conversation_service(service)
    purge_registry.register("agent_runs", service.purge)
    app.include_router(AgentRunRouter(service, logger).router, dependencies=protected)
    app.include_router(
        PlannerAgentRouter(
            planner_agent_service,
            planner_agent_logger,
            PlannerExecutionRecorder(service),
        ).router,
        dependencies=protected,
    )
    app.include_router(
        ConversationRouter(conversation_service).router, dependencies=protected
    )
    app.include_router(AdminRouter(purge_registry).router, dependencies=protected)
