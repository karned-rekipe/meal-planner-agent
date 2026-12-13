from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import date

import pytest

from application.services.agent_run_service import AgentRunService
from application.services.meal_plan_conversation_service import MealPlanConversationService
from application.services.planner_agent_service import PlannerAgentService
from domain.errors import PlanningInterpretationUnavailable
from domain.models.agent_run import AgentRun
from domain.models.conversation import (
    ConversationInterpretationContext,
    InvocationContext,
    NaturalLanguageSlotChange,
    PlanningCriteria,
    PlanningIntent,
)
from domain.models.planner_agent import CandidateRecipe
from domain.ports.output.meal_planning import MealPlanning
from domain.ports.output.planning_interpreter import PlanningInterpreter
from domain.ports.output.recipe_catalog import RecipeCatalog


class StubInterpreter(PlanningInterpreter):
    def __init__(self, *intents: PlanningIntent) -> None:
        self.intents = list(intents)
        self.contexts: list[ConversationInterpretationContext] = []

    async def interpret(self, context: ConversationInterpretationContext) -> PlanningIntent:
        self.contexts.append(context)
        return self.intents.pop(0)


class FailingInterpreter(PlanningInterpreter):
    async def interpret(self, context: ConversationInterpretationContext) -> PlanningIntent:
        raise PlanningInterpretationUnavailable("provider secret details")


class StubRecipes(RecipeCatalog):
    def __init__(self, candidates: tuple[CandidateRecipe, ...]) -> None:
        self.candidates = candidates

    async def list_meal_planner_candidates(
        self,
        invocation: InvocationContext,
    ) -> tuple[CandidateRecipe, ...]:
        return self.candidates


class StubPlanning(MealPlanning):
    def __init__(
        self,
        current_plan: dict | None = None,
        meal_slots: list[dict] | None = None,
        household_members: list[dict] | None = None,
    ) -> None:
        self.current_plan = current_plan
        self.meal_slots = meal_slots or [
            {"code": "lunch", "label": "Déjeuner", "position": 0},
            {"code": "dinner", "label": "Dîner", "position": 1},
        ]
        self.household_members = household_members or [
            {"uuid": "11111111-1111-4111-8111-111111111111", "name": "Alice"}
        ]
        self.created_payloads: list[dict] = []
        self.patch_calls: list[dict] = []
        self.read_count = 0

    async def load_context(self, invocation, *, plan_uuid, date_start, date_end):
        return {
            "available_plans": [],
            "tenant_preferences": {
                "exclusions": {"ingredients": [], "groups": []},
                "meal_slots": self.meal_slots,
            },
            "household_members": self.household_members,
            "household_schedule": {},
            "school_vacation_periods": [],
            "recent_recipe_uuids": [],
            "current_plan": self.current_plan if plan_uuid else None,
            "tools_called": ["list_meal_plans", "get_tenant_preferences"],
        }

    async def get_plan(self, invocation, plan_uuid):
        self.read_count += 1
        return self.current_plan

    async def create_plan(self, invocation, payload):
        self.created_payloads.append(payload)
        self.current_plan = {
            "uuid": "22222222-2222-4222-8222-222222222222",
            "version": 1,
            **payload,
        }
        return self.current_plan

    async def patch_plan(self, invocation, *, plan_uuid, expected_version, operations):
        self.patch_calls.append(
            {
                "plan_uuid": plan_uuid,
                "expected_version": expected_version,
                "operations": operations,
            }
        )
        assert self.current_plan is not None
        self.current_plan = {**self.current_plan, "version": expected_version + 1}
        return self.current_plan


class FailingReadPlanning(StubPlanning):
    async def load_context(self, invocation, *, plan_uuid, date_start, date_end):
        raise ConnectionError("private MCP endpoint detail")


class FailingWritePlanning(StubPlanning):
    async def patch_plan(self, invocation, *, plan_uuid, expected_version, operations):
        self.patch_calls.append(
            {
                "plan_uuid": plan_uuid,
                "expected_version": expected_version,
                "operations": operations,
            }
        )
        raise RuntimeError("private downstream detail")


class FailingPrevalidationPlanning(StubPlanning):
    async def get_plan(self, invocation, plan_uuid):
        self.read_count += 1
        raise ConnectionError("private prevalidation detail")


class FailingRereadPlanning(StubPlanning):
    async def get_plan(self, invocation, plan_uuid):
        self.read_count += 1
        raise ConnectionError("private reread detail")


class BlockingCreatePlanning(StubPlanning):
    def __init__(self) -> None:
        super().__init__()
        self.write_started = asyncio.Event()
        self.allow_write_to_finish = asyncio.Event()

    async def create_plan(self, invocation, payload):
        self.created_payloads.append(payload)
        self.write_started.set()
        await self.allow_write_to_finish.wait()
        self.current_plan = {
            "uuid": "22222222-2222-4222-8222-222222222222",
            "version": 1,
            **payload,
        }
        return self.current_plan


class MultiPlanPlanning(StubPlanning):
    def __init__(self, plans: dict[str, dict], current_plan: dict) -> None:
        super().__init__(current_plan)
        self.plans = plans
        self.requested_plan_uuids: list[str] = []

    async def get_plan(self, invocation, plan_uuid):
        self.requested_plan_uuids.append(plan_uuid)
        return self.plans.get(plan_uuid)


@pytest.fixture
def candidate() -> CandidateRecipe:
    return CandidateRecipe(
        recipe_uuid="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        title="Curry de légumes",
        season_months=(1, 2, 12),
        ingredient_uuids=("ingredient-carotte",),
        ingredient_names=("carotte",),
        groups=("légumes",),
        total_duration_min=25,
        difficulty=2,
        favorite=True,
        recipe_snapshot={
            "recipe_uuid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            "title": "Curry de légumes",
            "servings_default": 4,
            "ingredients": [],
            "snapshot_taken_at": "2026-12-13T00:00:00Z",
        },
    )


@pytest.fixture
def invocation() -> InvocationContext:
    return InvocationContext(
        user_id="alice",
        tenant_id="foyer-demo",
        authorization="Bearer redacted",
    )


def create_intent(candidate: CandidateRecipe) -> PlanningIntent:
    return PlanningIntent(
        intent="create",
        interpretation="Créer un dîner végétarien rapide.",
        plan_name="Planning test",
        date_start=date(2027, 1, 4),
        date_end=date(2027, 1, 4),
        criteria=PlanningCriteria(max_duration_min=30, strict_constraints=["moins de 30 minutes"]),
        slot_changes=[
            NaturalLanguageSlotChange(
                slot_date=date(2027, 1, 4),
                slot_code="dinner",
                action="add",
                recipe_uuid=candidate.recipe_uuid,
                headcount=2,
                member_names=["Alice"],
                reason="Recette rapide et compatible.",
            )
        ],
    )


def patch_intent(candidate: CandidateRecipe) -> PlanningIntent:
    return PlanningIntent(
        intent="modify",
        interpretation="Remplacer le dîner du lundi.",
        plan_uuid="33333333-3333-4333-8333-333333333333",
        slot_changes=[
            NaturalLanguageSlotChange(
                slot_date=date(2027, 1, 4),
                slot_code="dinner",
                action="replace",
                recipe_uuid=candidate.recipe_uuid,
                reason="Remplacement demandé.",
            )
        ],
    )


def existing_recipe_slot() -> dict:
    return {
        "date": "2027-01-04",
        "slot_code": "dinner",
        "items": [
            {
                "uuid": "item-existing",
                "item_type": "recipe",
                "recipe_uuid": "recipe-existing",
            }
        ],
    }


def make_service(interpreter, recipes, planning, repo, logger):
    return MealPlanConversationService(
        interpreter=interpreter,
        recipes=StubRecipes(recipes),
        planning=planning,
        planner=PlannerAgentService(),
        agent_runs=AgentRunService(repo, logger),
    )


async def test_proposal_never_writes_before_confirmation(candidate, invocation, repo, logger):
    planning = StubPlanning()
    service = make_service(StubInterpreter(create_intent(candidate)), (candidate,), planning, repo, logger)

    result = await service.propose(
        conversation_id="conversation-1",
        message="Planifie un dîner rapide lundi.",
        invocation=invocation,
        transport="mcp",
    )

    assert result.status == "confirmation_required"
    assert result.operation_type == "create"
    assert result.proposal_id
    assert planning.created_payloads == []
    assert planning.patch_calls == []
    assert result.changes[0].after == ["Curry de légumes"]
    assert result.execution_payload["initial_slots"][0]["member_ids"] == [
        "11111111-1111-4111-8111-111111111111"
    ]
    assert result.execution_payload["initial_slots"][0]["items"][0]["recipe_snapshot"]["title"] == (
        "Curry de légumes"
    )


async def test_create_confirmation_is_idempotent(candidate, invocation, repo, logger):
    planning = StubPlanning()
    service = make_service(StubInterpreter(create_intent(candidate)), (candidate,), planning, repo, logger)
    proposal = await service.propose(
        conversation_id="conversation-1",
        message="Planifie lundi.",
        invocation=invocation,
        transport="rest",
    )

    first = await service.confirm(
        conversation_id="conversation-1",
        proposal_id=proposal.proposal_id,
        invocation=invocation,
        transport="rest",
    )
    second = await service.confirm(
        conversation_id="conversation-1",
        proposal_id=proposal.proposal_id,
        invocation=invocation,
        transport="rest",
    )

    assert first.status == second.status == "applied"
    assert first.plan_uuid == "22222222-2222-4222-8222-222222222222"
    assert len(planning.created_payloads) == 1


async def test_cancel_is_idempotent_and_never_writes(candidate, invocation, repo, logger):
    planning = StubPlanning()
    service = make_service(StubInterpreter(create_intent(candidate)), (candidate,), planning, repo, logger)
    proposal = await service.propose(
        conversation_id="conversation-1",
        message="Planifie lundi.",
        invocation=invocation,
        transport="mcp",
    )

    first = await service.cancel(
        conversation_id="conversation-1",
        proposal_id=proposal.proposal_id,
        invocation=invocation,
        transport="mcp",
    )
    second = await service.cancel(
        conversation_id="conversation-1",
        proposal_id=proposal.proposal_id,
        invocation=invocation,
        transport="mcp",
    )

    assert first.status == second.status == "cancelled"
    assert first.changes == proposal.changes
    assert first.criteria == proposal.criteria
    assert planning.created_payloads == []
    assert planning.patch_calls == []


async def test_patch_requires_exact_version_and_applies_once(candidate, invocation, repo, logger):
    current_plan = {
        "uuid": "33333333-3333-4333-8333-333333333333",
        "version": 7,
        "status": "draft",
        "date_start": "2027-01-04",
        "date_end": "2027-01-10",
        "slots": [
            {
                "date": "2027-01-04",
                "slot_code": "dinner",
                "headcount": 2,
                "member_ids": [],
                "items": [
                    {
                        "uuid": "44444444-4444-4444-8444-444444444444",
                        "item_type": "recipe",
                        "recipe_uuid": "old-recipe",
                        "recipe_snapshot": {"title": "Ancienne recette"},
                    }
                ],
            }
        ],
    }
    planning = StubPlanning(current_plan)
    service = make_service(StubInterpreter(patch_intent(candidate)), (candidate,), planning, repo, logger)
    proposal = await service.propose(
        conversation_id="conversation-2",
        message="Remplace le dîner de lundi.",
        plan_uuid=current_plan["uuid"],
        invocation=invocation,
        transport="mcp",
    )

    rejected = await service.confirm(
        conversation_id="conversation-2",
        proposal_id=proposal.proposal_id,
        expected_version=6,
        invocation=invocation,
        transport="mcp",
    )
    applied = await service.confirm(
        conversation_id="conversation-2",
        proposal_id=proposal.proposal_id,
        expected_version=7,
        invocation=invocation,
        transport="mcp",
    )

    assert rejected.status == "conflict"
    assert rejected.changes == proposal.changes
    assert applied.status == "applied"
    assert len(planning.patch_calls) == 1
    assert [item["op"] for item in planning.patch_calls[0]["operations"]] == [
        "remove_item",
        "add_item",
    ]


async def test_concurrent_plan_change_returns_fresh_proposal(candidate, invocation, repo, logger):
    current_plan = {
        "uuid": "33333333-3333-4333-8333-333333333333",
        "version": 1,
        "status": "draft",
        "date_start": "2027-01-04",
        "date_end": "2027-01-10",
        "slots": [existing_recipe_slot()],
    }
    planning = StubPlanning(current_plan)
    interpreter = StubInterpreter(patch_intent(candidate), patch_intent(candidate))
    service = make_service(interpreter, (candidate,), planning, repo, logger)
    proposal = await service.propose(
        conversation_id="conversation-3",
        message="Remplace le dîner.",
        plan_uuid=current_plan["uuid"],
        invocation=invocation,
        transport="mcp",
    )
    planning.current_plan = {**current_plan, "version": 2}

    refreshed = await service.confirm(
        conversation_id="conversation-3",
        proposal_id=proposal.proposal_id,
        expected_version=1,
        invocation=invocation,
        transport="mcp",
    )

    assert refreshed.status == "confirmation_required"
    assert refreshed.proposal_id != proposal.proposal_id
    assert refreshed.expected_version == 2
    assert "plan_changed_since_proposal" in refreshed.warnings
    assert planning.patch_calls == []


async def test_proposal_cannot_be_confirmed_by_another_user(candidate, invocation, repo, logger):
    planning = StubPlanning()
    service = make_service(StubInterpreter(create_intent(candidate)), (candidate,), planning, repo, logger)
    proposal = await service.propose(
        conversation_id="shared-id",
        message="Planifie lundi.",
        invocation=invocation,
        transport="mcp",
    )

    result = await service.confirm(
        conversation_id="shared-id",
        proposal_id=proposal.proposal_id,
        invocation=InvocationContext(user_id="bob", tenant_id="foyer-demo"),
        transport="mcp",
    )

    assert result.status == "clarification_required"
    assert planning.created_payloads == []


async def test_unsupported_criteria_are_reported_without_proposal(candidate, invocation, repo, logger):
    intent = create_intent(candidate).model_copy(
        update={
            "criteria": PlanningCriteria(
                strict_constraints=["budget maximal de 20 euros"],
                unsupported_criteria=["budget"],
            )
        }
    )
    service = make_service(StubInterpreter(intent), (candidate,), StubPlanning(), repo, logger)

    result = await service.propose(
        conversation_id="conversation-4",
        message="Avec un budget de 20 euros.",
        invocation=invocation,
        transport="mcp",
    )

    assert result.status == "clarification_required"
    assert "budget" in result.message
    assert result.proposal_id is None


async def test_provider_error_is_redacted(candidate, invocation, repo, logger):
    service = make_service(FailingInterpreter(), (candidate,), StubPlanning(), repo, logger)

    result = await service.propose(
        conversation_id="conversation-5",
        message="Planifie lundi.",
        invocation=invocation,
        transport="mcp",
    )

    assert result.status == "failed"
    assert "secret" not in result.message
    runs = await repo.find_all()
    assert runs[0].error == "PlanningInterpretationUnavailable"


@pytest.mark.parametrize(
    ("date_start", "date_end", "expected_slots"),
    [
        (date(2027, 1, 4), date(2027, 1, 4), 1),
        (date(2027, 1, 4), date(2027, 1, 10), 7),
        (date(2027, 1, 4), date(2027, 1, 24), 21),
    ],
)
async def test_default_proposal_supports_custom_slot_and_non_week_periods(
    candidate,
    invocation,
    repo,
    logger,
    date_start,
    date_end,
    expected_slots,
):
    intent = PlanningIntent(
        intent="create",
        interpretation="Créer les brunchs de la période.",
        date_start=date_start,
        date_end=date_end,
    )
    planning = StubPlanning(
        meal_slots=[{"code": "brunch", "label": "Brunch", "position": 0}]
    )
    service = make_service(StubInterpreter(intent), (candidate,), planning, repo, logger)

    result = await service.propose(
        conversation_id=f"period-{expected_slots}",
        message="Planifie les brunchs.",
        invocation=invocation,
        transport="mcp",
    )

    assert result.status == "confirmation_required"
    assert len(result.execution_payload["initial_slots"]) == expected_slots
    assert {slot["slot_code"] for slot in result.execution_payload["initial_slots"]} == {
        "brunch"
    }


async def test_strict_filter_with_no_candidate_requires_clarification(
    candidate,
    invocation,
    repo,
    logger,
):
    intent = PlanningIntent(
        intent="create",
        interpretation="Exclure cette recette.",
        date_start=date(2027, 1, 4),
        date_end=date(2027, 1, 4),
        criteria=PlanningCriteria(
            strict_constraints=["sans cette recette"],
            excluded_recipe_uuids=[candidate.recipe_uuid],
        ),
    )
    service = make_service(StubInterpreter(intent), (candidate,), StubPlanning(), repo, logger)

    result = await service.propose(
        conversation_id="strict-no-candidate",
        message="Planifie sans cette recette.",
        invocation=invocation,
        transport="mcp",
    )

    assert result.status == "clarification_required"
    assert "no_eligible_recipe" in result.warnings


async def test_required_term_never_selects_an_unlabelled_candidate(
    candidate,
    invocation,
    repo,
    logger,
):
    intent = PlanningIntent(
        intent="create",
        interpretation="Créer un dîner végétarien.",
        date_start=date(2027, 1, 4),
        date_end=date(2027, 1, 4),
        criteria=PlanningCriteria(
            strict_constraints=["végétarien"],
            required_terms=["végétarien"],
        ),
    )
    service = make_service(StubInterpreter(intent), (candidate,), StubPlanning(), repo, logger)

    result = await service.propose(
        conversation_id="strict-required-term",
        message="Planifie un dîner végétarien.",
        invocation=invocation,
        transport="mcp",
    )

    assert result.status == "clarification_required"
    assert "no_eligible_recipe" in result.warnings


async def test_required_term_selects_an_explicitly_labelled_candidate(
    candidate,
    invocation,
    repo,
    logger,
):
    vegetarian = replace(candidate, tags=("végétarien",))
    intent = PlanningIntent(
        intent="create",
        interpretation="Créer un dîner végétarien.",
        date_start=date(2027, 1, 4),
        date_end=date(2027, 1, 4),
        criteria=PlanningCriteria(
            strict_constraints=["végétarien"],
            required_terms=["végétarien"],
        ),
    )
    service = make_service(StubInterpreter(intent), (vegetarian,), StubPlanning(), repo, logger)

    result = await service.propose(
        conversation_id="strict-required-term-supported",
        message="Planifie un dîner végétarien.",
        invocation=invocation,
        transport="mcp",
    )

    assert result.status == "confirmation_required"
    assert result.changes[0].after == [vegetarian.title]


@pytest.mark.parametrize(
    ("intent", "expected_status"),
    [
        (
            PlanningIntent(
                intent="clarify",
                interpretation="La date est ambiguë.",
                clarification_question="De quel lundi parlez-vous ?",
            ),
            "clarification_required",
        ),
        (
            PlanningIntent(intent="no_change", interpretation="Le dîner est déjà conservé."),
            "no_change",
        ),
    ],
)
async def test_ambiguous_and_no_change_turns_never_write(
    candidate,
    invocation,
    repo,
    logger,
    intent,
    expected_status,
):
    planning = StubPlanning()
    service = make_service(StubInterpreter(intent), (candidate,), planning, repo, logger)

    result = await service.propose(
        conversation_id=f"turn-{expected_status}",
        message="Et lundi ?",
        invocation=invocation,
        transport="rest",
    )

    assert result.status == expected_status
    assert planning.created_payloads == []
    assert planning.patch_calls == []


async def test_exchange_two_meals_builds_atomic_before_after_diff(
    candidate,
    invocation,
    repo,
    logger,
):
    other = CandidateRecipe(
        recipe_uuid="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
        title="Soupe de saison",
    )
    plan_uuid = "33333333-3333-4333-8333-333333333333"
    current_plan = {
        "uuid": plan_uuid,
        "version": 2,
        "status": "draft",
        "date_start": "2027-01-04",
        "date_end": "2027-01-05",
        "slots": [
            {
                "date": "2027-01-04",
                "slot_code": "dinner",
                "items": [
                    {
                        "uuid": "item-a",
                        "item_type": "recipe",
                        "recipe_uuid": candidate.recipe_uuid,
                        "recipe_snapshot": {"title": candidate.title},
                    }
                ],
            },
            {
                "date": "2027-01-05",
                "slot_code": "dinner",
                "items": [
                    {
                        "uuid": "item-b",
                        "item_type": "recipe",
                        "recipe_uuid": other.recipe_uuid,
                        "recipe_snapshot": {"title": other.title},
                    }
                ],
            },
        ],
    }
    intent = PlanningIntent(
        intent="modify",
        interpretation="Échanger les deux dîners.",
        plan_uuid=plan_uuid,
        slot_changes=[
            NaturalLanguageSlotChange(
                slot_date=date(2027, 1, 4),
                slot_code="dinner",
                action="replace",
                recipe_uuid=other.recipe_uuid,
                reason="Échange demandé.",
            ),
            NaturalLanguageSlotChange(
                slot_date=date(2027, 1, 5),
                slot_code="dinner",
                action="replace",
                recipe_uuid=candidate.recipe_uuid,
                reason="Échange demandé.",
            ),
        ],
    )
    planning = StubPlanning(current_plan)
    service = make_service(
        StubInterpreter(intent),
        (candidate, other),
        planning,
        repo,
        logger,
    )

    result = await service.propose(
        conversation_id="exchange",
        message="Échange les dîners de lundi et mardi.",
        plan_uuid=plan_uuid,
        invocation=invocation,
        transport="mcp",
    )

    assert result.status == "confirmation_required"
    assert [(change.before, change.after) for change in result.changes] == [
        ([candidate.title], [other.title]),
        ([other.title], [candidate.title]),
    ]
    assert [operation["op"] for operation in result.execution_payload["operations"]] == [
        "remove_item",
        "add_item",
        "remove_item",
        "add_item",
    ]


async def test_keep_remove_add_and_member_changes_are_translated(
    candidate,
    invocation,
    repo,
    logger,
):
    plan_uuid = "33333333-3333-4333-8333-333333333333"
    current_plan = {
        "uuid": plan_uuid,
        "version": 4,
        "status": "draft",
        "date_start": "2027-01-04",
        "date_end": "2027-01-04",
        "slots": [
            {
                "date": "2027-01-04",
                "slot_code": "lunch",
                "headcount": 2,
                "member_ids": [],
                "items": [
                    {
                        "uuid": "item-lunch",
                        "item_type": "recipe",
                        "recipe_uuid": "old-lunch",
                    }
                ],
            },
            {
                "date": "2027-01-04",
                "slot_code": "dinner",
                "items": [
                    {
                        "uuid": "item-dinner",
                        "item_type": "recipe",
                        "recipe_uuid": "old-dinner",
                    }
                ],
            },
        ],
    }
    intent = PlanningIntent(
        intent="modify",
        interpretation="Conserver, retirer et ajouter.",
        plan_uuid=plan_uuid,
        slot_changes=[
            NaturalLanguageSlotChange(
                slot_date=date(2027, 1, 4),
                slot_code="lunch",
                action="keep",
                reason="Conserver explicitement.",
            ),
            NaturalLanguageSlotChange(
                slot_date=date(2027, 1, 4),
                slot_code="dinner",
                action="remove",
                reason="Retirer le dîner.",
            ),
            NaturalLanguageSlotChange(
                slot_date=date(2027, 1, 4),
                slot_code="brunch",
                action="add",
                recipe_uuid=candidate.recipe_uuid,
                headcount=3,
                member_names=["Alice"],
                reason="Ajouter un brunch.",
            ),
        ],
    )
    service = make_service(
        StubInterpreter(intent),
        (candidate,),
        StubPlanning(current_plan),
        repo,
        logger,
    )

    result = await service.propose(
        conversation_id="mixed-operations",
        message="Garde le déjeuner, retire le dîner et ajoute un brunch pour Alice.",
        plan_uuid=plan_uuid,
        invocation=invocation,
        transport="mcp",
    )

    assert [change.action for change in result.changes] == ["keep", "remove", "add"]
    assert [operation["op"] for operation in result.execution_payload["operations"]] == [
        "remove_item",
        "add_item",
        "set_headcount",
        "set_members",
    ]


async def test_non_draft_plan_is_never_modified(candidate, invocation, repo, logger):
    current_plan = {
        "uuid": "33333333-3333-4333-8333-333333333333",
        "version": 1,
        "status": "confirmed",
        "slots": [],
    }
    service = make_service(
        StubInterpreter(patch_intent(candidate)),
        (candidate,),
        StubPlanning(current_plan),
        repo,
        logger,
    )

    result = await service.propose(
        conversation_id="confirmed-plan",
        message="Modifie le dîner.",
        plan_uuid=current_plan["uuid"],
        invocation=invocation,
        transport="mcp",
    )

    assert result.status == "clarification_required"
    assert "brouillon" in result.message


async def test_agent_runs_trace_tenant_user_tools_and_every_turn(
    candidate,
    invocation,
    repo,
    logger,
):
    current_plan = {
        "uuid": "33333333-3333-4333-8333-333333333333",
        "version": 7,
        "status": "draft",
        "date_start": "2027-01-04",
        "date_end": "2027-01-10",
        "slots": [existing_recipe_slot()],
    }
    planning = StubPlanning(current_plan)
    service = make_service(StubInterpreter(patch_intent(candidate)), (candidate,), planning, repo, logger)
    proposal = await service.propose(
        conversation_id="trace",
        message="Remplace le dîner.",
        plan_uuid=current_plan["uuid"],
        invocation=invocation,
        transport="mcp",
    )
    conflict = await service.confirm(
        conversation_id="trace",
        proposal_id=proposal.proposal_id,
        expected_version=6,
        invocation=invocation,
        transport="mcp",
    )
    cancelled = await service.cancel(
        conversation_id="trace",
        proposal_id=proposal.proposal_id,
        invocation=invocation,
        transport="mcp",
    )

    assert conflict.status == "conflict"
    assert cancelled.status == "cancelled"
    runs = await repo.find_all()
    assert len(runs) == 3
    assert all(run.tenant_id == "foyer-demo" for run in runs)
    assert all(run.user_id == "alice" for run in runs)
    assert "list_recipes" in runs[0].tools_called
    assert runs[1].input_payload["proposal_id"] == proposal.proposal_id
    assert runs[1].confirmed_proposal_id is None
    assert runs[2].confirmed_proposal_id == proposal.proposal_id


async def test_mcp_read_failure_is_redacted_and_traced(candidate, invocation, repo, logger):
    service = make_service(
        StubInterpreter(create_intent(candidate)),
        (candidate,),
        FailingReadPlanning(),
        repo,
        logger,
    )

    result = await service.propose(
        conversation_id="mcp-read-failure",
        message="Planifie lundi.",
        invocation=invocation,
        transport="mcp",
    )

    assert result.status == "failed"
    assert "private" not in result.message
    runs = await repo.find_all()
    assert runs[0].error == "ConnectionError"


async def test_write_failure_is_not_retried_or_exposed(candidate, invocation, repo, logger):
    current_plan = {
        "uuid": "33333333-3333-4333-8333-333333333333",
        "version": 7,
        "status": "draft",
        "date_start": "2027-01-04",
        "date_end": "2027-01-10",
        "slots": [existing_recipe_slot()],
    }
    planning = FailingWritePlanning(current_plan)
    service = make_service(
        StubInterpreter(patch_intent(candidate)),
        (candidate,),
        planning,
        repo,
        logger,
    )
    proposal = await service.propose(
        conversation_id="mcp-write-failure",
        message="Remplace le dîner.",
        plan_uuid=current_plan["uuid"],
        invocation=invocation,
        transport="mcp",
    )

    result = await service.confirm(
        conversation_id="mcp-write-failure",
        proposal_id=proposal.proposal_id,
        expected_version=7,
        invocation=invocation,
        transport="mcp",
    )

    assert result.status == "conflict"
    assert result.warnings == ["write_not_retried"]
    assert "private" not in result.message
    assert len(planning.patch_calls) == 1
    runs = await repo.find_all()
    assert runs[-1].error == "RuntimeError"


async def test_explicit_zero_headcount_is_preserved(candidate, invocation, repo, logger):
    intent = create_intent(candidate).model_copy(
        update={
            "slot_changes": [
                NaturalLanguageSlotChange(
                    slot_date=date(2027, 1, 4),
                    slot_code="dinner",
                    action="add",
                    recipe_uuid=candidate.recipe_uuid,
                    headcount=0,
                )
            ]
        }
    )
    service = make_service(
        StubInterpreter(intent),
        (candidate,),
        StubPlanning(),
        repo,
        logger,
    )

    result = await service.propose(
        conversation_id="zero-headcount",
        message="Crée le créneau sans personne présente.",
        invocation=invocation,
        transport="mcp",
    )

    assert result.execution_payload["initial_slots"][0]["headcount"] == 0


async def test_unknown_member_is_never_ignored_silently(candidate, invocation, repo, logger):
    intent = create_intent(candidate).model_copy(
        update={
            "slot_changes": [
                NaturalLanguageSlotChange(
                    slot_date=date(2027, 1, 4),
                    slot_code="dinner",
                    action="add",
                    recipe_uuid=candidate.recipe_uuid,
                    member_names=["Personne inconnue"],
                )
            ]
        }
    )
    service = make_service(
        StubInterpreter(intent),
        (candidate,),
        StubPlanning(),
        repo,
        logger,
    )

    result = await service.propose(
        conversation_id="unknown-member",
        message="Planifie pour une personne inconnue.",
        invocation=invocation,
        transport="mcp",
    )

    assert result.status == "clarification_required"
    assert "member_not_found:Personne inconnue" in result.warnings


async def test_selected_plan_uuid_reloads_the_matching_plan(candidate, invocation, repo, logger):
    plan_a = {
        "uuid": "aaaaaaaa-1111-4111-8111-111111111111",
        "version": 1,
        "status": "draft",
        "slots": [],
    }
    plan_b = {
        "uuid": "bbbbbbbb-2222-4222-8222-222222222222",
        "version": 5,
        "status": "draft",
        "date_start": "2027-01-04",
        "date_end": "2027-01-10",
        "slots": [existing_recipe_slot()],
    }
    intent = patch_intent(candidate).model_copy(update={"plan_uuid": plan_b["uuid"]})
    planning = MultiPlanPlanning({plan_a["uuid"]: plan_a, plan_b["uuid"]: plan_b}, plan_a)
    service = make_service(StubInterpreter(intent), (candidate,), planning, repo, logger)

    result = await service.propose(
        conversation_id="selected-plan",
        message="Modifie plutôt le plan B.",
        plan_uuid=plan_a["uuid"],
        invocation=invocation,
        transport="mcp",
    )

    assert result.plan_uuid == plan_b["uuid"]
    assert result.expected_version == 5
    assert planning.requested_plan_uuids == [plan_b["uuid"]]


async def test_uncertain_create_result_is_never_replayed(candidate, invocation, repo, logger):
    planning = FailingRereadPlanning()
    service = make_service(StubInterpreter(create_intent(candidate)), (candidate,), planning, repo, logger)
    proposal = await service.propose(
        conversation_id="uncertain-create",
        message="Planifie lundi.",
        invocation=invocation,
        transport="mcp",
    )

    first = await service.confirm(
        conversation_id="uncertain-create",
        proposal_id=proposal.proposal_id,
        invocation=invocation,
        transport="mcp",
    )
    second = await service.confirm(
        conversation_id="uncertain-create",
        proposal_id=proposal.proposal_id,
        invocation=invocation,
        transport="mcp",
    )

    assert first.status == second.status == "failed"
    assert "write_not_retried" in second.warnings
    assert len(planning.created_payloads) == 1


async def test_confirmation_attempt_without_result_is_never_replayed(
    candidate,
    invocation,
    repo,
    logger,
):
    planning = StubPlanning()
    service = make_service(StubInterpreter(create_intent(candidate)), (candidate,), planning, repo, logger)
    proposal = await service.propose(
        conversation_id="crashed-confirmation",
        message="Planifie lundi.",
        invocation=invocation,
        transport="mcp",
    )
    await repo.create(
        AgentRun(
            name="confirm_meal_plan_proposal",
            conversation_id="crashed-confirmation",
            tenant_id=invocation.tenant_id,
            user_id=invocation.user_id,
            confirmed_proposal_id=proposal.proposal_id,
            transport="mcp",
            input_payload={"proposal_id": proposal.proposal_id},
        )
    )

    result = await service.confirm(
        conversation_id="crashed-confirmation",
        proposal_id=proposal.proposal_id,
        invocation=invocation,
        transport="mcp",
    )

    assert result.status == "failed"
    assert "write_outcome_unknown" in result.warnings
    assert planning.created_payloads == []


async def test_confirmation_and_cancellation_share_the_same_lock(
    candidate,
    invocation,
    repo,
    logger,
):
    planning = BlockingCreatePlanning()
    service = make_service(StubInterpreter(create_intent(candidate)), (candidate,), planning, repo, logger)
    proposal = await service.propose(
        conversation_id="confirm-cancel-race",
        message="Planifie lundi.",
        invocation=invocation,
        transport="mcp",
    )

    confirmation = asyncio.create_task(
        service.confirm(
            conversation_id="confirm-cancel-race",
            proposal_id=proposal.proposal_id,
            invocation=invocation,
            transport="mcp",
        )
    )
    await planning.write_started.wait()
    cancellation = asyncio.create_task(
        service.cancel(
            conversation_id="confirm-cancel-race",
            proposal_id=proposal.proposal_id,
            invocation=invocation,
            transport="mcp",
        )
    )
    await asyncio.sleep(0)
    assert not cancellation.done()

    planning.allow_write_to_finish.set()
    confirmed, cancelled = await asyncio.gather(confirmation, cancellation)

    assert confirmed.status == "applied"
    assert cancelled.status == "applied"
    assert len(planning.created_payloads) == 1


async def test_remove_targets_only_the_requested_item(candidate, invocation, repo, logger):
    plan_uuid = "33333333-3333-4333-8333-333333333333"
    current_plan = {
        "uuid": plan_uuid,
        "version": 2,
        "status": "draft",
        "date_start": "2027-01-04",
        "date_end": "2027-01-04",
        "slots": [
            {
                "date": "2027-01-04",
                "slot_code": "dinner",
                "items": [
                    {
                        "uuid": "item-main",
                        "item_type": "recipe",
                        "recipe_uuid": "recipe-main",
                        "recipe_snapshot": {"title": "Plat principal"},
                    },
                    {
                        "uuid": "item-dessert",
                        "item_type": "recipe",
                        "recipe_uuid": "recipe-dessert",
                        "recipe_snapshot": {"title": "Dessert"},
                    },
                ],
            }
        ],
    }
    intent = PlanningIntent(
        intent="modify",
        interpretation="Retirer seulement le dessert.",
        plan_uuid=plan_uuid,
        slot_changes=[
            NaturalLanguageSlotChange(
                slot_date=date(2027, 1, 4),
                slot_code="dinner",
                action="remove",
                item_uuid="item-dessert",
            )
        ],
    )
    service = make_service(
        StubInterpreter(intent),
        (candidate,),
        StubPlanning(current_plan),
        repo,
        logger,
    )

    result = await service.propose(
        conversation_id="targeted-remove",
        message="Retire le dessert.",
        plan_uuid=plan_uuid,
        invocation=invocation,
        transport="mcp",
    )

    assert result.execution_payload["operations"] == [
        {
            "op": "remove_item",
            "slot_date": "2027-01-04",
            "slot_code": "dinner",
            "item_uuid": "item-dessert",
        }
    ]
    assert result.changes[0].before == ["Plat principal", "Dessert"]
    assert result.changes[0].after == ["Plat principal"]


async def test_replace_targets_only_the_requested_item(candidate, invocation, repo, logger):
    plan_uuid = "33333333-3333-4333-8333-333333333333"
    current_plan = {
        "uuid": plan_uuid,
        "version": 2,
        "status": "draft",
        "slots": [
            {
                "date": "2027-01-04",
                "slot_code": "dinner",
                "items": [
                    {
                        "uuid": "item-main",
                        "item_type": "recipe",
                        "recipe_uuid": "recipe-main",
                        "recipe_snapshot": {"title": "Plat principal"},
                    },
                    {
                        "uuid": "item-dessert",
                        "item_type": "recipe",
                        "recipe_uuid": "recipe-dessert",
                        "recipe_snapshot": {"title": "Dessert"},
                    },
                ],
            }
        ],
    }
    intent = PlanningIntent(
        intent="modify",
        interpretation="Remplacer seulement le dessert.",
        plan_uuid=plan_uuid,
        slot_changes=[
            NaturalLanguageSlotChange(
                slot_date=date(2027, 1, 4),
                slot_code="dinner",
                action="replace",
                item_uuid="item-dessert",
                recipe_uuid=candidate.recipe_uuid,
            )
        ],
    )
    service = make_service(
        StubInterpreter(intent),
        (candidate,),
        StubPlanning(current_plan),
        repo,
        logger,
    )

    result = await service.propose(
        conversation_id="targeted-replace",
        message="Remplace le dessert.",
        plan_uuid=plan_uuid,
        invocation=invocation,
        transport="mcp",
    )

    assert [operation["op"] for operation in result.execution_payload["operations"]] == [
        "remove_item",
        "add_item",
    ]
    assert result.execution_payload["operations"][0]["item_uuid"] == "item-dessert"
    assert result.changes[0].after == ["Plat principal", candidate.title]


async def test_multiple_items_require_an_explicit_target(candidate, invocation, repo, logger):
    plan_uuid = "33333333-3333-4333-8333-333333333333"
    current_plan = {
        "uuid": plan_uuid,
        "version": 2,
        "status": "draft",
        "slots": [
            {
                "date": "2027-01-04",
                "slot_code": "dinner",
                "items": [
                    {"uuid": "item-a", "item_type": "recipe", "recipe_uuid": "recipe-a"},
                    {"uuid": "item-b", "item_type": "recipe", "recipe_uuid": "recipe-b"},
                ],
            }
        ],
    }
    intent = PlanningIntent(
        intent="modify",
        interpretation="Retirer un élément ambigu.",
        plan_uuid=plan_uuid,
        slot_changes=[
            NaturalLanguageSlotChange(
                slot_date=date(2027, 1, 4),
                slot_code="dinner",
                action="remove",
            )
        ],
    )
    service = make_service(
        StubInterpreter(intent),
        (candidate,),
        StubPlanning(current_plan),
        repo,
        logger,
    )

    result = await service.propose(
        conversation_id="ambiguous-target",
        message="Retire un élément.",
        plan_uuid=plan_uuid,
        invocation=invocation,
        transport="mcp",
    )

    assert result.status == "clarification_required"
    assert "target_item_required:2027-01-04:dinner" in result.warnings


async def test_add_diff_preserves_existing_recipe_titles(candidate, invocation, repo, logger):
    plan_uuid = "33333333-3333-4333-8333-333333333333"
    current_plan = {
        "uuid": plan_uuid,
        "version": 3,
        "status": "draft",
        "slots": [
            {
                "date": "2027-01-04",
                "slot_code": "dinner",
                "items": [
                    {
                        "uuid": "item-existing",
                        "item_type": "recipe",
                        "recipe_uuid": "recipe-existing",
                        "recipe_snapshot": {"title": "Entrée existante"},
                    }
                ],
            }
        ],
    }
    intent = PlanningIntent(
        intent="modify",
        interpretation="Ajouter un plat.",
        plan_uuid=plan_uuid,
        slot_changes=[
            NaturalLanguageSlotChange(
                slot_date=date(2027, 1, 4),
                slot_code="dinner",
                action="add",
                recipe_uuid=candidate.recipe_uuid,
            )
        ],
    )
    service = make_service(
        StubInterpreter(intent),
        (candidate,),
        StubPlanning(current_plan),
        repo,
        logger,
    )

    result = await service.propose(
        conversation_id="add-diff",
        message="Ajoute un plat.",
        plan_uuid=plan_uuid,
        invocation=invocation,
        transport="mcp",
    )

    assert result.changes[0].before == ["Entrée existante"]
    assert result.changes[0].after == ["Entrée existante", candidate.title]


async def test_ambiguous_member_name_requires_clarification(candidate, invocation, repo, logger):
    intent = create_intent(candidate)
    planning = StubPlanning(
        household_members=[
            {"uuid": "member-a", "name": "Alex"},
            {"uuid": "member-b", "name": "Alex"},
        ]
    )
    change = intent.slot_changes[0].model_copy(update={"member_names": ["Alex"]})
    intent = intent.model_copy(update={"slot_changes": [change]})
    service = make_service(StubInterpreter(intent), (candidate,), planning, repo, logger)

    result = await service.propose(
        conversation_id="ambiguous-member",
        message="Planifie pour Alex.",
        invocation=invocation,
        transport="mcp",
    )

    assert result.status == "clarification_required"
    assert "member_ambiguous:Alex" in result.warnings


async def test_conversation_history_is_cumulative(candidate, invocation, repo, logger):
    interpreter = StubInterpreter(
        create_intent(candidate),
        PlanningIntent(intent="no_change", interpretation="Aucun changement."),
        PlanningIntent(intent="clarify", interpretation="Précision requise."),
    )
    service = make_service(interpreter, (candidate,), StubPlanning(), repo, logger)

    await service.propose(
        conversation_id="history",
        message="Planifie lundi.",
        date_start=date(2027, 1, 4),
        date_end=date(2027, 1, 4),
        invocation=invocation,
        transport="mcp",
    )
    await service.propose(
        conversation_id="history",
        message="Ne change rien.",
        invocation=invocation,
        transport="mcp",
    )
    await service.propose(
        conversation_id="history",
        message="Seulement les dîners.",
        invocation=invocation,
        transport="mcp",
    )

    history = interpreter.contexts[2].conversation_history
    assert [turn["input"]["message"] for turn in history] == [
        "Planifie lundi.",
        "Ne change rien.",
    ]
    assert history[0]["input"]["date_start"] == "2027-01-04"
    assert history[0]["output"]["criteria"] is not None


async def test_prevalidation_read_failure_is_redacted_and_traced(
    candidate,
    invocation,
    repo,
    logger,
):
    current_plan = {
        "uuid": "33333333-3333-4333-8333-333333333333",
        "version": 7,
        "status": "draft",
        "date_start": "2027-01-04",
        "date_end": "2027-01-10",
        "slots": [existing_recipe_slot()],
    }
    planning = FailingPrevalidationPlanning(current_plan)
    service = make_service(
        StubInterpreter(patch_intent(candidate)),
        (candidate,),
        planning,
        repo,
        logger,
    )
    proposal = await service.propose(
        conversation_id="prevalidation-failure",
        message="Remplace le dîner.",
        plan_uuid=current_plan["uuid"],
        invocation=invocation,
        transport="mcp",
    )

    result = await service.confirm(
        conversation_id="prevalidation-failure",
        proposal_id=proposal.proposal_id,
        expected_version=7,
        invocation=invocation,
        transport="mcp",
    )

    assert result.status == "conflict"
    assert "prevalidation_read_failed" in result.warnings
    assert planning.patch_calls == []
    runs = await repo.find_all()
    assert runs[-1].error == "ConnectionError"


async def test_default_week_with_one_candidate_covers_every_slot(
    candidate,
    invocation,
    repo,
    logger,
):
    intent = PlanningIntent(
        intent="create",
        interpretation="Planifier toute la semaine.",
        date_start=date(2027, 1, 4),
        date_end=date(2027, 1, 10),
    )
    service = make_service(
        StubInterpreter(intent),
        (candidate,),
        StubPlanning(),
        repo,
        logger,
    )

    result = await service.propose(
        conversation_id="full-coverage",
        message="Planifie la semaine.",
        invocation=invocation,
        transport="mcp",
    )

    assert len(result.execution_payload["initial_slots"]) == 14
    assert not any(warning.startswith("no_candidate:") for warning in result.warnings)
