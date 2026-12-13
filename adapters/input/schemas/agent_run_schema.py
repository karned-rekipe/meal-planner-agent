from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator
from uuid import UUID as StdUUID

from arclith.adapters.input.schemas.base_schema import BaseSchema


class AgentRunCreateSchema(BaseModel):
    name: str = Field(
        ...,
        description="Nom de l'ingrédient.",
        examples = ["Farine de blé", "Sel fin"],
        min_length = 1
    )

    @field_validator("name", mode = "before")
    @classmethod
    def name_not_empty(cls, v: str) -> str:
        if isinstance(v, str) and not v.strip():
            raise ValueError("Name cannot be empty")
        return v


class AgentRunPatchSchema(AgentRunCreateSchema):
    name: str | None = Field(  # type: ignore[assignment]
        None,
        description="Nouveau nom de l'ingrédient. Ignoré si absent.",
        examples=["Farine complète", None],
    )


class AgentRunUpdateSchema(AgentRunCreateSchema):
    pass


class AgentRunCreatedSchema(BaseModel):
    uuid: StdUUID = Field(
        description="Identifiant unique de l'ingrédient créé (UUIDv7).",
        examples=["01951234-5678-7abc-def0-123456789abc"],
    )


class AgentRunSchema(BaseSchema):
    name: str = Field(
        ...,
        description="Nom de l'opération agentique.",
        examples=["propose_meal_plan_conversation"],
    )
    status: Literal["running", "success", "failed", "cancelled"]
    input_payload: dict[str, Any] = Field(default_factory=dict)
    output_payload: Any | None = None
    duration_ms: int | None = None
    error: str | None = None
    transport: Literal["rest", "mcp"] | None = None
    conversation_id: str | None = None
    tenant_id: str | None = None
    user_id: str | None = None
    proposal_id: str | None = None
    confirmed_proposal_id: str | None = None
    tools_called: list[str] = Field(default_factory=list)
