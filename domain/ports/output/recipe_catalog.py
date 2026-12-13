from abc import ABC, abstractmethod

from domain.models.conversation import InvocationContext
from domain.models.planner_agent import CandidateRecipe


class RecipeCatalog(ABC):
    @abstractmethod
    async def list_meal_planner_candidates(
        self,
        invocation: InvocationContext,
    ) -> tuple[CandidateRecipe, ...]:
        """Return active recipes that are eligible for meal planning."""
