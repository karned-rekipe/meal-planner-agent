from application.services.agent_run_service import AgentRunService
from application.services.meal_plan_conversation_service import MealPlanConversationService
from application.services.planner_agent_service import PlannerAgentService
from adapters.output.llm import PydanticAIPlanningInterpreter
from adapters.output.mcp import FastMCPMealPlanning, FastMCPRecipeCatalog
from adapters.output.mcp.client import FastMCPToolClient
from infrastructure.conversation_config import load_mcp_settings


def build_conversation_service(agent_runs: AgentRunService) -> MealPlanConversationService:
    settings = load_mcp_settings()
    return MealPlanConversationService(
        interpreter=PydanticAIPlanningInterpreter(),
        recipes=FastMCPRecipeCatalog(
            FastMCPToolClient(settings.recipe_url, settings.timeout_seconds)
        ),
        planning=FastMCPMealPlanning(
            FastMCPToolClient(settings.meal_planner_url, settings.timeout_seconds)
        ),
        planner=PlannerAgentService(),
        agent_runs=agent_runs,
    )
