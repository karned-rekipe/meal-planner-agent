from abc import ABC, abstractmethod

from domain.models.conversation import ConversationInterpretationContext, PlanningIntent


class PlanningInterpreter(ABC):
    @abstractmethod
    async def interpret(self, context: ConversationInterpretationContext) -> PlanningIntent:
        """Convert one natural-language turn into a structured, non-mutating intent."""
