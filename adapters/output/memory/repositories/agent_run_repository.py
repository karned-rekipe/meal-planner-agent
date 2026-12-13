from arclith.adapters.output.memory.repository import InMemoryRepository
from domain.models.agent_run import AgentRun
from domain.ports.output.agent_run_repository import AgentRunRepository


class InMemoryAgentRunRepository(InMemoryRepository[AgentRun], AgentRunRepository):
    async def find_by_name(self, name: str) -> list[AgentRun]:
        return [i for i in self._store.values() if name.lower() in i.name.lower() and not i.is_deleted]

    async def find_page_by_name(self, name: str, offset: int = 0, limit: int | None = None) -> tuple[list[AgentRun], int]:
        filtered = [i for i in self._store.values() if name.lower() in i.name.lower() and not i.is_deleted]
        total = len(filtered)
        page = filtered[offset: offset + limit] if limit is not None else filtered[offset:]
        return page, total

    async def find_latest_conversation(self, conversation_id: str, user_id: str) -> AgentRun | None:
        matches = [
            item
            for item in self._store.values()
            if item.conversation_id == conversation_id and item.user_id == user_id and not item.is_deleted
        ]
        return max(matches, key=lambda item: item.created_at, default=None)

    async def find_conversation_history(
        self,
        conversation_id: str,
        user_id: str,
        limit: int = 20,
    ) -> list[AgentRun]:
        matches = [
            item
            for item in self._store.values()
            if item.conversation_id == conversation_id and item.user_id == user_id and not item.is_deleted
        ]
        return sorted(matches, key=lambda item: item.created_at)[-limit:]

    async def find_proposal(self, conversation_id: str, user_id: str, proposal_id: str) -> AgentRun | None:
        return next(
            (
                item
                for item in self._store.values()
                if item.conversation_id == conversation_id
                and item.user_id == user_id
                and item.proposal_id == proposal_id
                and not item.is_deleted
            ),
            None,
        )

    async def find_confirmation(self, conversation_id: str, user_id: str, proposal_id: str) -> AgentRun | None:
        matches = [
            item
            for item in self._store.values()
            if item.conversation_id == conversation_id
            and item.user_id == user_id
            and item.confirmed_proposal_id == proposal_id
            and not item.is_deleted
        ]
        return max(matches, key=lambda item: item.created_at, default=None)
