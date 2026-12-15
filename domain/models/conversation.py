from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from domain.models.planner_agent import CandidateRecipe

ConversationStatus = Literal[
    "clarification_required",
    "proposal_ready",
    "confirmation_required",
    "applied",
    "conflict",
    "cancelled",
    "no_change",
    "failed",
]


@dataclass(frozen=True, slots=True)
class InvocationContext:
    """Authenticated caller data forwarded to downstream MCP servers, never persisted."""

    user_id: str
    tenant_id: str | None = None
    membership_id: str | None = None
    authorization: str | None = None
    request_id: str | None = None


class PlanningCriteria(BaseModel):
    strict_constraints: list[str] = Field(default_factory=list)
    soft_preferences: list[str] = Field(default_factory=list)
    excluded_recipe_uuids: list[str] = Field(default_factory=list)
    excluded_ingredient_uuids: list[str] = Field(default_factory=list)
    excluded_groups: list[str] = Field(default_factory=list)
    excluded_terms: list[str] = Field(default_factory=list)
    required_terms: list[str] = Field(default_factory=list)
    max_duration_min: int | None = Field(default=None, ge=1, le=1440)
    max_difficulty: int | None = Field(default=None, ge=1, le=5)
    favorites_only: bool = False
    unsupported_criteria: list[str] = Field(default_factory=list)


class NaturalLanguageSlotChange(BaseModel):
    slot_date: date
    slot_code: str = Field(..., min_length=1, max_length=80)
    action: Literal["add", "replace", "remove", "keep"]
    recipe_uuid: str | None = None
    item_uuid: str | None = None
    replace_all_recipe_items: bool = False
    headcount: int | None = Field(default=None, ge=0, le=20)
    member_names: list[str] = Field(default_factory=list)
    reason: str = ""

    @model_validator(mode="after")
    def recipe_is_required_for_add_or_replace(self) -> "NaturalLanguageSlotChange":
        if self.action in {"add", "replace"} and not self.recipe_uuid:
            raise ValueError("recipe_uuid is required for add or replace")
        if self.item_uuid and self.replace_all_recipe_items:
            raise ValueError(
                "item_uuid and replace_all_recipe_items are mutually exclusive"
            )
        return self


class PlanningIntent(BaseModel):
    intent: Literal["create", "modify", "clarify", "no_change"]
    interpretation: str
    plan_uuid: str | None = None
    plan_name: str | None = None
    date_start: date | None = None
    date_end: date | None = None
    slot_codes: list[str] = Field(default_factory=list)
    default_headcount: int | None = Field(default=None, ge=0, le=20)
    criteria: PlanningCriteria = Field(default_factory=PlanningCriteria)
    slot_changes: list[NaturalLanguageSlotChange] = Field(default_factory=list)
    clarification_question: str | None = None
    warnings: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_period(self) -> "PlanningIntent":
        if self.date_start and self.date_end:
            if self.date_end < self.date_start:
                raise ValueError("date_end must be greater than or equal to date_start")
            if (self.date_end - self.date_start).days + 1 > 31:
                raise ValueError("period cannot exceed 31 days")
        return self


class ConversationInterpretationContext(BaseModel):
    message: str
    today: date
    requested_plan_uuid: str | None = None
    requested_date_start: date | None = None
    requested_date_end: date | None = None
    previous_turn: dict[str, Any] | None = None
    conversation_history: list[dict[str, Any]] = Field(default_factory=list)
    current_plan: dict[str, Any] | None = None
    available_plans: list[dict[str, Any]] = Field(default_factory=list)
    candidates: list[CandidateRecipe] = Field(default_factory=list)
    tenant_preferences: dict[str, Any] = Field(default_factory=dict)
    household_members: list[dict[str, Any]] = Field(default_factory=list)
    household_schedule: dict[str, Any] = Field(default_factory=dict)
    school_vacation_periods: list[dict[str, Any]] = Field(default_factory=list)
    recent_recipe_uuids: list[str] = Field(default_factory=list)

    model_config = {"arbitrary_types_allowed": True}


class ProposalChange(BaseModel):
    slot_date: date
    slot_code: str
    action: Literal["add", "replace", "remove", "keep", "set_headcount", "set_members"]
    before: list[str] = Field(default_factory=list)
    after: list[str] = Field(default_factory=list)
    reason: str = ""


class MealPlanConversationResult(BaseModel):
    status: ConversationStatus
    conversation_id: str
    message: str
    interpretation: str | None = None
    proposal_id: str | None = None
    plan_uuid: str | None = None
    expected_version: int | None = None
    date_start: date | None = None
    date_end: date | None = None
    criteria: PlanningCriteria | None = None
    changes: list[ProposalChange] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    tools_called: list[str] = Field(default_factory=list)
    operation_type: Literal["create", "patch"] | None = None
    execution_payload: dict[str, Any] | None = None
    persisted_plan: dict[str, Any] | None = None


def candidate_to_prompt_data(candidate: CandidateRecipe) -> dict[str, Any]:
    return {
        "recipe_uuid": candidate.recipe_uuid,
        "title": candidate.title,
        "season_months": list(candidate.season_months),
        "ingredient_uuids": list(candidate.ingredient_uuids),
        "ingredient_names": list(candidate.ingredient_names),
        "groups": list(candidate.groups),
        "green_score": candidate.green_score,
        "total_duration_min": candidate.total_duration_min,
        "difficulty": candidate.difficulty,
        "favorite": candidate.favorite,
        "tags": list(candidate.tags),
    }
