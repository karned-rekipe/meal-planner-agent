import re

from arclith.adapters.output.mongodb.config import MongoDBConfig
from arclith.adapters.output.mongodb.repository import MongoDBRepository
from arclith.domain.ports.logger import Logger
from domain.models.agent_run import AgentRun
from domain.ports.output.agent_run_repository import AgentRunRepository


class MongoDBAgentRunRepository(MongoDBRepository[AgentRun], AgentRunRepository):
    def __init__(self, config: MongoDBConfig, logger: Logger) -> None:
        super().__init__(config, AgentRun, logger)

    async def find_by_name(self, name: str) -> list[AgentRun]:
        async with self._collection() as col:
            escaped_name = re.escape(name)
            return [
                self._from_doc(doc)
                async for doc in col.find(
                    {"name": {"$regex": escaped_name, "$options": "i"}, "deleted_at": None}
                )
            ]

    async def find_page_by_name(self, name: str, offset: int = 0, limit: int | None = None) -> tuple[list[AgentRun], int]:
        """Single-query pagination with name filter via $facet."""
        from typing import Any, cast
        from collections.abc import Mapping, Sequence
        
        escaped_name = re.escape(name)
        data_pipeline: list[dict] = [{"$skip": offset}]
        if limit is not None:
            data_pipeline.append({"$limit": limit})
        pipeline: Sequence[Mapping[str, Any]] = cast(
            Sequence[Mapping[str, Any]],
            [
                {"$match": {"name": {"$regex": escaped_name, "$options": "i"}, "deleted_at": None}},
                {"$facet": {
                    "data": data_pipeline,
                    "total": [{"$count": "count"}],
                }},
            ]
        )
        async with self._collection() as col:
            result = await col.aggregate(pipeline).to_list(length=1)
        if not result:
            return [], 0
        facet = result[0]
        items = [self._from_doc(doc) for doc in facet.get("data", [])]
        total = facet["total"][0]["count"] if facet.get("total") else 0
        return items, total

    async def find_latest_conversation(self, conversation_id: str, user_id: str) -> AgentRun | None:
        async with self._collection() as col:
            docs = await (
                col.find(
                    {
                        "conversation_id": conversation_id,
                        "user_id": user_id,
                        "deleted_at": None,
                    }
                )
                .sort("created_at", -1)
                .limit(1)
                .to_list(length=1)
            )
        return self._from_doc(docs[0]) if docs else None

    async def find_conversation_history(
        self,
        conversation_id: str,
        user_id: str,
        limit: int = 20,
    ) -> list[AgentRun]:
        async with self._collection() as col:
            docs = await (
                col.find(
                    {
                        "conversation_id": conversation_id,
                        "user_id": user_id,
                        "deleted_at": None,
                    }
                )
                .sort("created_at", -1)
                .limit(limit)
                .to_list(length=limit)
            )
        return [self._from_doc(doc) for doc in reversed(docs)]

    async def find_proposal(self, conversation_id: str, user_id: str, proposal_id: str) -> AgentRun | None:
        async with self._collection() as col:
            doc = await col.find_one(
                {
                    "conversation_id": conversation_id,
                    "user_id": user_id,
                    "proposal_id": proposal_id,
                    "deleted_at": None,
                }
            )
        return self._from_doc(doc) if doc else None

    async def find_confirmation(self, conversation_id: str, user_id: str, proposal_id: str) -> AgentRun | None:
        async with self._collection() as col:
            docs = await (
                col.find(
                    {
                        "conversation_id": conversation_id,
                        "user_id": user_id,
                        "confirmed_proposal_id": proposal_id,
                        "deleted_at": None,
                    }
                )
                .sort("created_at", -1)
                .limit(1)
                .to_list(length=1)
            )
        return self._from_doc(docs[0]) if docs else None

