from arclith.adapters.output.duckdb.repository import DuckDBRepository
from domain.models.agent_run import AgentRun
from domain.ports.output.agent_run_repository import AgentRunRepository


class DuckDBAgentRunRepository(DuckDBRepository[AgentRun], AgentRunRepository):
    def __init__(self, path: str) -> None:
        super().__init__(path, AgentRun)

    # noinspection SqlNoDataSourceInspection
    async def find_by_name(self, name: str) -> list[AgentRun]:
        rows = self._fetch(
            f"SELECT * FROM {self._table} WHERE deleted_at IS NULL AND lower(name) LIKE ?",  # nosec B608
            [f"%{name.lower()}%"],
        )
        return [self._row_to_entity(r) for r in rows]

    # noinspection SqlNoDataSourceInspection
    async def find_page_by_name(self, name: str, offset: int = 0, limit: int | None = None) -> tuple[list[AgentRun], int]:
        """Single-query pagination with name filter via window function."""
        limit_clause = f"LIMIT {limit}" if limit is not None else ""
        rows = self._fetch(
            f"SELECT *, COUNT(*) OVER () AS __total FROM {self._table} "  # nosec B608
            f"WHERE deleted_at IS NULL AND lower(name) LIKE ? "
            f"ORDER BY rowid OFFSET {offset} {limit_clause}",
            [f"%{name.lower()}%"],
        )
        total = int(rows[0]["__total"]) if rows else 0
        return [self._row_to_entity({k: v for k, v in r.items() if k != "__total"}) for r in rows], total

    async def find_latest_conversation(self, conversation_id: str, user_id: str) -> AgentRun | None:
        matches = [
            item
            for item in await self.find_all()
            if item.conversation_id == conversation_id and item.user_id == user_id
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
            for item in await self.find_all()
            if item.conversation_id == conversation_id and item.user_id == user_id
        ]
        return sorted(matches, key=lambda item: item.created_at)[-limit:]

    async def find_proposal(self, conversation_id: str, user_id: str, proposal_id: str) -> AgentRun | None:
        return next(
            (
                item
                for item in await self.find_all()
                if item.conversation_id == conversation_id
                and item.user_id == user_id
                and item.proposal_id == proposal_id
            ),
            None,
        )

    async def find_confirmation(self, conversation_id: str, user_id: str, proposal_id: str) -> AgentRun | None:
        matches = [
            item
            for item in await self.find_all()
            if item.conversation_id == conversation_id
            and item.user_id == user_id
            and item.confirmed_proposal_id == proposal_id
        ]
        return max(matches, key=lambda item: item.created_at, default=None)

