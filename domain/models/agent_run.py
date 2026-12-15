from typing import Any, Literal

from pydantic import Field, field_validator

from arclith.domain.models.entity import Entity


class AgentRun(Entity):
    name: str = Field(
        ...,
        description="Nom de l'opération agentique",
        examples=["propose_meal_plan_conversation", "confirm_meal_plan_proposal"],
    )
    status: Literal["running", "success", "failed", "cancelled"] = "running"
    input_payload: dict[str, Any] = Field(default_factory=dict)
    output_payload: Any | None = None
    duration_ms: int | None = None
    error: str | None = None
    transport: Literal["rest", "mcp"] | None = None
    conversation_id: str | None = None
    tenant_id: str | None = None
    membership_id: str | None = None
    user_id: str | None = None
    request_id: str | None = None
    proposal_id: str | None = None
    confirmed_proposal_id: str | None = None
    tools_called: list[str] = Field(default_factory=list)

    @field_validator("name", mode="before")
    @classmethod
    def strip_name(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("AgentRun name cannot be empty")
        return stripped
