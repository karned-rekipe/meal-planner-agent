from abc import abstractmethod

from arclith.domain.ports.repository import Repository
from domain.models.agent_run import AgentRun


class AgentRunRepository(Repository[AgentRun]):
    @abstractmethod
    async def find_by_name(self, name: str) -> list[AgentRun]:
        pass

    @abstractmethod
    async def find_page_by_name(self, name: str, offset: int = 0, limit: int | None = None) -> tuple[list[AgentRun], int]:
        """Return a page of agent_runs matching name filter and the total count."""
        pass

    @abstractmethod
    async def find_latest_conversation(self, conversation_id: str, user_id: str) -> AgentRun | None:
        pass

    @abstractmethod
    async def find_conversation_history(
        self,
        conversation_id: str,
        user_id: str,
        limit: int = 20,
    ) -> list[AgentRun]:
        pass

    @abstractmethod
    async def find_proposal(self, conversation_id: str, user_id: str, proposal_id: str) -> AgentRun | None:
        pass

    @abstractmethod
    async def find_confirmation(self, conversation_id: str, user_id: str, proposal_id: str) -> AgentRun | None:
        pass

