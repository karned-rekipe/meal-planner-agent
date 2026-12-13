from __future__ import annotations

import asyncio
from datetime import date
from time import perf_counter
from typing import Any, Literal
from uuid import uuid4

from application.services.agent_run_service import AgentRunService
from application.services.planner_agent_service import PlannerAgentService
from domain.errors import PlanningInterpretationUnavailable
from domain.models.agent_run import AgentRun
from domain.models.conversation import (
    ConversationInterpretationContext,
    InvocationContext,
    MealPlanConversationResult,
    NaturalLanguageSlotChange,
    PlanningCriteria,
    PlanningIntent,
    ProposalChange,
)
from domain.models.planner_agent import CandidateRecipe, WeekProposalContext
from domain.ports.output.meal_planning import MealPlanning
from domain.ports.output.planning_interpreter import PlanningInterpreter
from domain.ports.output.recipe_catalog import RecipeCatalog

Transport = Literal["rest", "mcp"]
CONVERSATION_HISTORY_LIMIT = 20


class MealPlanConversationService:
    """Orchestrate natural-language planning without writing before confirmation."""

    def __init__(
        self,
        *,
        interpreter: PlanningInterpreter,
        recipes: RecipeCatalog,
        planning: MealPlanning,
        planner: PlannerAgentService,
        agent_runs: AgentRunService,
    ) -> None:
        self._interpreter = interpreter
        self._recipes = recipes
        self._planning = planning
        self._planner = planner
        self._agent_runs = agent_runs
        self._confirmation_locks: dict[str, asyncio.Lock] = {}

    async def propose(
        self,
        *,
        conversation_id: str,
        message: str,
        invocation: InvocationContext,
        transport: Transport,
        plan_uuid: str | None = None,
        date_start: date | None = None,
        date_end: date | None = None,
        extra_warnings: list[str] | None = None,
    ) -> MealPlanConversationResult:
        history = await self._agent_runs.find_conversation_history(
            conversation_id,
            invocation.user_id,
            CONVERSATION_HISTORY_LIMIT,
        )
        run = await self._agent_runs.create(
            AgentRun(
                name="propose_meal_plan_conversation",
                conversation_id=conversation_id,
                tenant_id=invocation.tenant_id,
                user_id=invocation.user_id,
                transport=transport,
                input_payload={
                    "message": message,
                    "plan_uuid": plan_uuid,
                    "date_start": date_start.isoformat() if date_start else None,
                    "date_end": date_end.isoformat() if date_end else None,
                },
            )
        )
        started = perf_counter()
        try:
            candidates, planning_context, intent, tools_called = await self._interpret_request(
                message=message,
                invocation=invocation,
                plan_uuid=plan_uuid,
                date_start=date_start,
                date_end=date_end,
                history=history,
            )
            current_plan = await self._resolve_current_plan(
                intent,
                planning_context.get("current_plan"),
                plan_uuid,
                invocation,
                tools_called,
            )
            result = self._build_result(
                conversation_id=conversation_id,
                intent=intent,
                requested_date_start=date_start,
                requested_date_end=date_end,
                candidates=candidates,
                planning_context=planning_context,
                current_plan=current_plan,
                extra_warnings=extra_warnings or [],
            )
            result.tools_called = list(dict.fromkeys(tools_called))
            run.status = "success"
            run.output_payload = result.model_dump(mode="json")
            run.proposal_id = result.proposal_id
            run.tools_called = result.tools_called
            run.duration_ms = round((perf_counter() - started) * 1000)
            await self._agent_runs.update(run)
            return result
        except PlanningInterpretationUnavailable as exc:
            return await self._fail_run(
                run,
                started,
                conversation_id,
                "Le service d’interprétation est temporairement indisponible.",
                type(exc).__name__,
            )
        except Exception as exc:
            return await self._fail_run(
                run,
                started,
                conversation_id,
                "La proposition n’a pas pu être calculée. Aucune modification n’a été effectuée.",
                type(exc).__name__,
            )

    async def _interpret_request(
        self,
        *,
        message: str,
        invocation: InvocationContext,
        plan_uuid: str | None,
        date_start: date | None,
        date_end: date | None,
        history: list[AgentRun],
    ) -> tuple[tuple[CandidateRecipe, ...], dict[str, Any], PlanningIntent, list[str]]:
        candidates, planning_context = await asyncio.gather(
            self._recipes.list_meal_planner_candidates(invocation),
            self._planning.load_context(
                invocation,
                plan_uuid=plan_uuid,
                date_start=date_start,
                date_end=date_end,
            ),
        )
        context = ConversationInterpretationContext(
            message=message,
            today=date.today(),
            requested_plan_uuid=plan_uuid,
            requested_date_start=date_start,
            requested_date_end=date_end,
            previous_turn=self._previous_output(history),
            conversation_history=self._history_payload(history),
            current_plan=planning_context.get("current_plan"),
            available_plans=planning_context.get("available_plans", []),
            candidates=list(candidates),
            tenant_preferences=planning_context.get("tenant_preferences", {}),
            household_members=planning_context.get("household_members", []),
            household_schedule=planning_context.get("household_schedule", {}),
            school_vacation_periods=planning_context.get("school_vacation_periods", []),
            recent_recipe_uuids=planning_context.get("recent_recipe_uuids", []),
        )
        intent = await self._interpreter.interpret(context)
        tools_called = ["list_recipes", *planning_context.get("tools_called", []), "llm.interpret"]
        return candidates, planning_context, intent, tools_called

    @staticmethod
    def _previous_output(history: list[AgentRun]) -> dict[str, Any] | None:
        if not history:
            return None
        output = history[-1].output_payload
        return output if isinstance(output, dict) else None

    @staticmethod
    def _history_payload(history: list[AgentRun]) -> list[dict[str, Any]]:
        return [
            {
                "operation": run.name,
                "status": run.status,
                "input": run.input_payload,
                "output": run.output_payload,
                "proposal_id": run.proposal_id,
                "confirmed_proposal_id": run.confirmed_proposal_id,
            }
            for run in history
        ]

    async def _resolve_current_plan(
        self,
        intent: PlanningIntent,
        current_plan: dict[str, Any] | None,
        requested_plan_uuid: str | None,
        invocation: InvocationContext,
        tools_called: list[str],
    ) -> dict[str, Any] | None:
        selected_plan_uuid = intent.plan_uuid or requested_plan_uuid
        if intent.intent != "modify" or not selected_plan_uuid:
            return current_plan
        if current_plan is not None and str(current_plan.get("uuid")) == selected_plan_uuid:
            return current_plan
        tools_called.append("get_meal_plan")
        return await self._planning.get_plan(invocation, selected_plan_uuid)

    async def confirm(
        self,
        *,
        conversation_id: str,
        proposal_id: str,
        invocation: InvocationContext,
        transport: Transport,
        expected_version: int | None = None,
    ) -> MealPlanConversationResult:
        lock = self._confirmation_locks.setdefault(proposal_id, asyncio.Lock())
        async with lock:
            existing = await self._agent_runs.find_confirmation(
                conversation_id,
                invocation.user_id,
                proposal_id,
            )
            if existing:
                result = self._existing_confirmation_result(existing, conversation_id, proposal_id)
                return await self._record_outcome(
                    name="confirm_meal_plan_proposal",
                    proposal_id=proposal_id,
                    result=result,
                    invocation=invocation,
                    transport=transport,
                    input_payload={"proposal_id": proposal_id, "expected_version": expected_version},
                    error=existing.error,
                )
            loaded = await self._load_confirmable_proposal(
                conversation_id,
                invocation.user_id,
                proposal_id,
            )
            if isinstance(loaded, MealPlanConversationResult):
                return await self._record_outcome(
                    name="confirm_meal_plan_proposal",
                    proposal_id=proposal_id,
                    result=loaded,
                    invocation=invocation,
                    transport=transport,
                    input_payload={"proposal_id": proposal_id, "expected_version": expected_version},
                )
            proposal_run, proposal = loaded
            version_conflict = self._version_conflict(
                conversation_id,
                proposal_id,
                proposal,
                expected_version,
            )
            if version_conflict:
                return await self._record_outcome(
                    name="confirm_meal_plan_proposal",
                    proposal_id=proposal_id,
                    result=version_conflict,
                    invocation=invocation,
                    transport=transport,
                    input_payload={"proposal_id": proposal_id, "expected_version": expected_version},
                )
            try:
                refreshed = await self._refresh_stale_patch(
                    proposal_run,
                    proposal,
                    invocation,
                    transport,
                )
            except Exception as exc:
                failed = proposal.model_copy(
                    update={
                        "status": "conflict",
                        "message": (
                            "L’état courant du plan n’a pas pu être vérifié. "
                            "Aucune modification n’a été effectuée."
                        ),
                        "warnings": [*proposal.warnings, "prevalidation_read_failed"],
                    }
                )
                return await self._record_outcome(
                    name="confirm_meal_plan_proposal",
                    proposal_id=proposal_id,
                    result=failed,
                    invocation=invocation,
                    transport=transport,
                    input_payload={"proposal_id": proposal_id, "expected_version": expected_version},
                    error=type(exc).__name__,
                )
            if refreshed:
                return await self._record_outcome(
                    name="confirm_meal_plan_proposal",
                    proposal_id=proposal_id,
                    result=refreshed,
                    invocation=invocation,
                    transport=transport,
                    input_payload={"proposal_id": proposal_id, "expected_version": expected_version},
                )
            return await self._apply_proposal(
                conversation_id=conversation_id,
                proposal_id=proposal_id,
                proposal=proposal,
                invocation=invocation,
                transport=transport,
                expected_version=expected_version,
            )

    @staticmethod
    def _existing_confirmation_result(
        existing: AgentRun,
        conversation_id: str,
        proposal_id: str,
    ) -> MealPlanConversationResult:
        if isinstance(existing.output_payload, dict):
            return MealPlanConversationResult.model_validate(existing.output_payload)
        return MealPlanConversationResult(
            status="failed",
            conversation_id=conversation_id,
            proposal_id=proposal_id,
            message=(
                "Une tentative d’écriture a déjà commencé, mais son résultat est incertain. "
                "Aucune nouvelle écriture n’a été lancée ; relisez le planning avant de continuer."
            ),
            warnings=["write_outcome_unknown", "write_not_retried"],
        )

    async def _load_confirmable_proposal(
        self,
        conversation_id: str,
        user_id: str,
        proposal_id: str,
    ) -> tuple[AgentRun, MealPlanConversationResult] | MealPlanConversationResult:
        proposal_run = await self._agent_runs.find_proposal(conversation_id, user_id, proposal_id)
        if proposal_run is None or not isinstance(proposal_run.output_payload, dict):
            return self._simple_result(
                status="clarification_required",
                conversation_id=conversation_id,
                message="Cette proposition est introuvable ou n’appartient pas à cette conversation.",
            )
        proposal = MealPlanConversationResult.model_validate(proposal_run.output_payload)
        if proposal.status == "confirmation_required" and proposal.execution_payload:
            return proposal_run, proposal
        return self._simple_result(
            status="no_change",
            conversation_id=conversation_id,
            message="Cette réponse ne contient aucune proposition à confirmer.",
        )

    @staticmethod
    def _version_conflict(
        conversation_id: str,
        proposal_id: str,
        proposal: MealPlanConversationResult,
        expected_version: int | None,
    ) -> MealPlanConversationResult | None:
        if proposal.operation_type != "patch":
            return None
        if expected_version is not None and expected_version == proposal.expected_version:
            return None
        return proposal.model_copy(
            update={
                "status": "conflict",
                "conversation_id": conversation_id,
                "proposal_id": proposal_id,
                "message": (
                    "La confirmation doit reprendre exactement la version affichée avec la proposition. "
                    "Aucune modification n’a été effectuée."
                ),
                "warnings": [*proposal.warnings, "expected_version_required"],
            }
        )

    async def _refresh_stale_patch(
        self,
        proposal_run: AgentRun,
        proposal: MealPlanConversationResult,
        invocation: InvocationContext,
        transport: Transport,
    ) -> MealPlanConversationResult | None:
        if proposal.operation_type != "patch":
            return None
        current = await self._planning.get_plan(invocation, proposal.plan_uuid or "")
        if current is not None and current.get("version") == proposal.expected_version:
            return None
        original = proposal_run.input_payload
        return await self.propose(
            conversation_id=proposal.conversation_id,
            message=str(original.get("message", "Recalcule la proposition")),
            invocation=invocation,
            transport=transport,
            plan_uuid=proposal.plan_uuid,
            date_start=self._parse_date(original.get("date_start")),
            date_end=self._parse_date(original.get("date_end")),
            extra_warnings=["plan_changed_since_proposal"],
        )

    async def _apply_proposal(
        self,
        *,
        conversation_id: str,
        proposal_id: str,
        proposal: MealPlanConversationResult,
        invocation: InvocationContext,
        transport: Transport,
        expected_version: int | None,
    ) -> MealPlanConversationResult:
        run = await self._agent_runs.create(
            AgentRun(
                name="confirm_meal_plan_proposal",
                conversation_id=conversation_id,
                tenant_id=invocation.tenant_id,
                user_id=invocation.user_id,
                confirmed_proposal_id=proposal_id,
                transport=transport,
                input_payload={"proposal_id": proposal_id, "expected_version": expected_version},
            )
        )
        started = perf_counter()
        try:
            persisted, write_tool = await self._write_proposal(proposal, invocation)
            plan_uuid = str(persisted.get("uuid") or proposal.plan_uuid)
            reread = await self._planning.get_plan(invocation, plan_uuid)
            result = proposal.model_copy(
                update={
                    "status": "applied",
                    "message": "La proposition a été appliquée et relue depuis Meal Planner.",
                    "plan_uuid": plan_uuid,
                    "expected_version": reread.get("version") if reread else persisted.get("version"),
                    "tools_called": [*proposal.tools_called, write_tool, "get_meal_plan"],
                    "persisted_plan": reread or persisted,
                }
            )
            run.status = "success"
            run.output_payload = result.model_dump(mode="json")
            run.tools_called = [write_tool, "get_meal_plan"]
            run.duration_ms = round((perf_counter() - started) * 1000)
            await self._agent_runs.update(run)
            return result
        except Exception as exc:
            result = proposal.model_copy(
                update={
                    "status": "conflict" if proposal.operation_type == "patch" else "failed",
                    "conversation_id": conversation_id,
                    "proposal_id": proposal_id,
                    "message": (
                        "Le plan a changé ou l’écriture a été refusée. Aucune écriture n’a été rejouée. "
                        "Demandez une nouvelle proposition."
                    ),
                    "warnings": [*proposal.warnings, "write_not_retried"],
                }
            )
            run.status = "failed"
            run.error = type(exc).__name__
            run.output_payload = result.model_dump(mode="json")
            run.duration_ms = round((perf_counter() - started) * 1000)
            await self._agent_runs.update(run)
            return result

    async def _write_proposal(
        self,
        proposal: MealPlanConversationResult,
        invocation: InvocationContext,
    ) -> tuple[dict[str, Any], str]:
        payload = proposal.execution_payload or {}
        if proposal.operation_type == "create":
            return await self._planning.create_plan(invocation, payload), "create_meal_plan"
        persisted = await self._planning.patch_plan(
            invocation,
            plan_uuid=proposal.plan_uuid or "",
            expected_version=proposal.expected_version or 0,
            operations=payload.get("operations", []),
        )
        return persisted, "patch_meal_plan_slots"

    async def cancel(
        self,
        *,
        conversation_id: str,
        proposal_id: str,
        invocation: InvocationContext,
        transport: Transport,
    ) -> MealPlanConversationResult:
        lock = self._confirmation_locks.setdefault(proposal_id, asyncio.Lock())
        async with lock:
            return await self._cancel_locked(
                conversation_id=conversation_id,
                proposal_id=proposal_id,
                invocation=invocation,
                transport=transport,
            )

    async def _cancel_locked(
        self,
        *,
        conversation_id: str,
        proposal_id: str,
        invocation: InvocationContext,
        transport: Transport,
    ) -> MealPlanConversationResult:
        existing = await self._agent_runs.find_confirmation(
            conversation_id,
            invocation.user_id,
            proposal_id,
        )
        if existing:
            result = self._existing_confirmation_result(existing, conversation_id, proposal_id)
            return await self._record_outcome(
                name="cancel_meal_plan_proposal",
                proposal_id=proposal_id,
                result=result,
                invocation=invocation,
                transport=transport,
                input_payload={"proposal_id": proposal_id},
                error=existing.error,
            )
        proposal = await self._agent_runs.find_proposal(
            conversation_id,
            invocation.user_id,
            proposal_id,
        )
        if proposal is None or not isinstance(proposal.output_payload, dict):
            result = self._simple_result(
                status="clarification_required",
                conversation_id=conversation_id,
                message="Cette proposition est introuvable ou n’appartient pas à cette conversation.",
            )
            return await self._record_outcome(
                name="cancel_meal_plan_proposal",
                proposal_id=proposal_id,
                result=result,
                invocation=invocation,
                transport=transport,
                input_payload={"proposal_id": proposal_id},
            )
        proposal_result = MealPlanConversationResult.model_validate(proposal.output_payload)
        result = proposal_result.model_copy(
            update={
                "status": "cancelled",
                "conversation_id": conversation_id,
                "proposal_id": proposal_id,
                "message": "La proposition a été annulée. Aucune modification n’a été effectuée.",
            }
        )
        return await self._record_outcome(
            name="cancel_meal_plan_proposal",
            proposal_id=proposal_id,
            result=result,
            invocation=invocation,
            transport=transport,
            input_payload={"proposal_id": proposal_id},
        )

    async def _record_outcome(
        self,
        *,
        name: str,
        proposal_id: str,
        result: MealPlanConversationResult,
        invocation: InvocationContext,
        transport: Transport,
        input_payload: dict[str, Any],
        error: str | None = None,
    ) -> MealPlanConversationResult:
        status: Literal["success", "failed", "cancelled"] = "success"
        if result.status == "failed":
            status = "failed"
        if result.status == "cancelled":
            status = "cancelled"
        await self._agent_runs.create(
            AgentRun(
                name=name,
                status=status,
                conversation_id=result.conversation_id,
                tenant_id=invocation.tenant_id,
                user_id=invocation.user_id,
                confirmed_proposal_id=(
                    proposal_id
                    if result.status in {"applied", "cancelled", "confirmation_required"}
                    else None
                ),
                transport=transport,
                input_payload=input_payload,
                output_payload=result.model_dump(mode="json"),
                error=error,
            )
        )
        return result

    def _build_result(
        self,
        *,
        conversation_id: str,
        intent: PlanningIntent,
        requested_date_start: date | None,
        requested_date_end: date | None,
        candidates: tuple[CandidateRecipe, ...],
        planning_context: dict[str, Any],
        current_plan: dict[str, Any] | None,
        extra_warnings: list[str],
    ) -> MealPlanConversationResult:
        terminal = self._terminal_intent_result(conversation_id, intent, extra_warnings)
        if terminal:
            return terminal

        criteria = self._merge_tenant_exclusions(intent.criteria, planning_context)
        if criteria.unsupported_criteria:
            return self._simple_result(
                status="clarification_required",
                conversation_id=conversation_id,
                message=(
                    "Certains critères ne sont pas encore vérifiables : "
                    + ", ".join(criteria.unsupported_criteria)
                    + ". Précisez si la proposition peut continuer sans eux."
                ),
                interpretation=intent.interpretation,
                warnings=["unsupported_strict_criteria", *intent.warnings, *extra_warnings],
                criteria=criteria,
            )
        eligible = tuple(item for item in candidates if self._matches_criteria(item, criteria))
        candidate_by_uuid = {item.recipe_uuid: item for item in eligible}
        date_start = intent.date_start or requested_date_start
        date_end = intent.date_end or requested_date_end
        if intent.intent == "create":
            return self._build_create_result(
                conversation_id,
                intent,
                criteria,
                eligible,
                candidate_by_uuid,
                date_start,
                date_end,
                planning_context,
                extra_warnings,
            )
        return self._build_patch_result(
            conversation_id,
            intent,
            criteria,
            candidate_by_uuid,
            current_plan,
            planning_context,
            extra_warnings,
        )

    def _terminal_intent_result(
        self,
        conversation_id: str,
        intent: PlanningIntent,
        extra_warnings: list[str],
    ) -> MealPlanConversationResult | None:
        if intent.intent == "clarify":
            return self._simple_result(
                status="clarification_required",
                conversation_id=conversation_id,
                message=intent.clarification_question or "Une précision est nécessaire.",
                interpretation=intent.interpretation,
                warnings=[*intent.warnings, *extra_warnings],
            )
        if intent.intent == "no_change":
            return self._simple_result(
                status="no_change",
                conversation_id=conversation_id,
                message="La demande ne produit aucun changement.",
                interpretation=intent.interpretation,
                warnings=[*intent.warnings, *extra_warnings],
            )
        return None

    def _build_create_result(
        self,
        conversation_id: str,
        intent: PlanningIntent,
        criteria: PlanningCriteria,
        eligible: tuple[CandidateRecipe, ...],
        candidate_by_uuid: dict[str, CandidateRecipe],
        date_start: date | None,
        date_end: date | None,
        planning_context: dict[str, Any],
        extra_warnings: list[str],
    ) -> MealPlanConversationResult:
        if not date_start or not date_end:
            return self._simple_result(
                status="clarification_required",
                conversation_id=conversation_id,
                message="Quelle période dois-je planifier ?",
                interpretation=intent.interpretation,
                criteria=criteria,
            )
        generation_warnings: list[str] = []
        slot_changes = intent.slot_changes
        if not slot_changes:
            slot_changes, generation_warnings = self._default_slot_changes(
                intent,
                eligible,
                date_start,
                date_end,
                planning_context,
            )
        return self._create_proposal(
            conversation_id,
            intent,
            criteria,
            slot_changes,
            candidate_by_uuid,
            date_start,
            date_end,
            [
                *extra_warnings,
                *self._soft_preference_warnings(criteria),
                *generation_warnings,
            ],
            planning_context,
        )

    def _build_patch_result(
        self,
        conversation_id: str,
        intent: PlanningIntent,
        criteria: PlanningCriteria,
        candidate_by_uuid: dict[str, CandidateRecipe],
        current_plan: dict[str, Any] | None,
        planning_context: dict[str, Any],
        extra_warnings: list[str],
    ) -> MealPlanConversationResult:
        if current_plan is None:
            return self._simple_result(
                status="clarification_required",
                conversation_id=conversation_id,
                message="Quel planning existant dois-je modifier ?",
                interpretation=intent.interpretation,
                criteria=criteria,
            )
        if current_plan.get("status") != "draft":
            return self._simple_result(
                status="clarification_required",
                conversation_id=conversation_id,
                message="Seul un planning en brouillon peut être modifié par ce dialogue.",
                interpretation=intent.interpretation,
                criteria=criteria,
            )
        return self._patch_proposal(
            conversation_id,
            intent,
            criteria,
            candidate_by_uuid,
            current_plan,
            [*extra_warnings, *self._soft_preference_warnings(criteria)],
            planning_context,
        )

    def _create_proposal(
        self,
        conversation_id: str,
        intent: PlanningIntent,
        criteria: PlanningCriteria,
        slot_changes: list[NaturalLanguageSlotChange],
        candidates: dict[str, CandidateRecipe],
        date_start: date,
        date_end: date,
        warnings: list[str],
        planning_context: dict[str, Any],
    ) -> MealPlanConversationResult:
        initial_slots: list[dict[str, Any]] = []
        changes: list[ProposalChange] = []
        invalid: list[str] = []
        for change in slot_changes:
            slot, proposal_change, error = self._translate_create_change(
                change,
                candidates,
                date_start,
                date_end,
                intent.default_headcount,
                planning_context,
            )
            if slot:
                initial_slots.append(slot)
            if proposal_change:
                changes.append(proposal_change)
            if error:
                invalid.append(error)
        if invalid:
            return self._simple_result(
                status="clarification_required",
                conversation_id=conversation_id,
                message=(
                    "La proposition contient une recette indisponible, un créneau hors période "
                    "ou un membre inconnu."
                ),
                interpretation=intent.interpretation,
                criteria=criteria,
                warnings=[*warnings, *invalid],
            )
        if not initial_slots:
            return self._simple_result(
                status="clarification_required",
                conversation_id=conversation_id,
                message="Aucune recette éligible ne permet de construire cette proposition.",
                interpretation=intent.interpretation,
                criteria=criteria,
                warnings=[*warnings, "no_eligible_recipe"],
            )
        proposal_id = str(uuid4())
        return MealPlanConversationResult(
            status="confirmation_required",
            conversation_id=conversation_id,
            message="Voici le planning proposé. Confirmez cette version pour créer le brouillon.",
            interpretation=intent.interpretation,
            proposal_id=proposal_id,
            date_start=date_start,
            date_end=date_end,
            criteria=criteria,
            changes=changes,
            warnings=[*warnings, *intent.warnings],
            operation_type="create",
            execution_payload={
                "name": intent.plan_name or f"Planning du {date_start.isoformat()} au {date_end.isoformat()}",
                "date_start": date_start.isoformat(),
                "date_end": date_end.isoformat(),
                "status": "draft",
                "initial_slots": initial_slots,
            },
        )

    def _translate_create_change(
        self,
        change: NaturalLanguageSlotChange,
        candidates: dict[str, CandidateRecipe],
        date_start: date,
        date_end: date,
        default_headcount: int | None,
        planning_context: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, ProposalChange | None, str | None]:
        if not date_start <= change.slot_date <= date_end:
            return None, None, f"slot_outside_period:{change.slot_date}:{change.slot_code}"
        if change.action in {"remove", "keep"}:
            return None, None, None
        candidate = candidates.get(change.recipe_uuid or "")
        if candidate is None:
            return None, None, f"recipe_not_eligible:{change.recipe_uuid}"
        member_ids, member_errors = self._resolve_member_ids(
            change.member_names,
            planning_context,
        )
        if member_errors:
            return None, None, ";".join(member_errors)
        slot = {
            "date": change.slot_date.isoformat(),
            "slot_code": change.slot_code,
            "headcount": (
                change.headcount
                if change.headcount is not None
                else default_headcount
            ),
            "member_ids": member_ids,
            "items": [self._recipe_item_payload(candidate)],
        }
        preview = ProposalChange(
            slot_date=change.slot_date,
            slot_code=change.slot_code,
            action="add",
            after=[candidate.title],
            reason=change.reason,
        )
        return slot, preview, None

    def _patch_proposal(
        self,
        conversation_id: str,
        intent: PlanningIntent,
        criteria: PlanningCriteria,
        candidates: dict[str, CandidateRecipe],
        current_plan: dict[str, Any],
        warnings: list[str],
        planning_context: dict[str, Any],
    ) -> MealPlanConversationResult:
        slots = {
            (str(slot.get("date")), str(slot.get("slot_code"))): slot
            for slot in current_plan.get("slots", [])
        }
        operations: list[dict[str, Any]] = []
        changes: list[ProposalChange] = []
        invalid: list[str] = []
        for change in intent.slot_changes:
            slot = slots.get((change.slot_date.isoformat(), change.slot_code))
            change_operations, proposal_change, error = self._translate_patch_change(
                change,
                slot,
                candidates,
                planning_context,
            )
            operations.extend(change_operations)
            if proposal_change:
                changes.append(proposal_change)
            if error:
                invalid.append(error)
        if invalid:
            return self._simple_result(
                status="clarification_required",
                conversation_id=conversation_id,
                message=(
                    "La modification cible un élément absent, une recette non éligible "
                    "ou un membre inconnu."
                ),
                interpretation=intent.interpretation,
                criteria=criteria,
                warnings=[*warnings, *invalid],
            )
        if not operations:
            return self._simple_result(
                status="no_change",
                conversation_id=conversation_id,
                message="La demande ne produit aucun changement à appliquer.",
                interpretation=intent.interpretation,
                criteria=criteria,
                warnings=[*warnings, *intent.warnings],
            )
        proposal_id = str(uuid4())
        return MealPlanConversationResult(
            status="confirmation_required",
            conversation_id=conversation_id,
            message="Voici les changements proposés. Confirmez cette version pour les appliquer.",
            interpretation=intent.interpretation,
            proposal_id=proposal_id,
            plan_uuid=str(current_plan.get("uuid")),
            expected_version=int(current_plan.get("version", 0)),
            date_start=self._parse_date(current_plan.get("date_start")),
            date_end=self._parse_date(current_plan.get("date_end")),
            criteria=criteria,
            changes=changes,
            warnings=[*warnings, *intent.warnings],
            operation_type="patch",
            execution_payload={"operations": operations},
        )

    def _translate_patch_change(
        self,
        change: NaturalLanguageSlotChange,
        slot: dict[str, Any] | None,
        candidates: dict[str, CandidateRecipe],
        planning_context: dict[str, Any],
    ) -> tuple[list[dict[str, Any]], ProposalChange | None, str | None]:
        if slot is None and change.action != "add":
            return [], None, f"slot_not_found:{change.slot_date}:{change.slot_code}"
        recipe_items = [
            item
            for item in (slot or {}).get("items", [])
            if item.get("item_type") == "recipe"
        ]
        before = self._recipe_titles(recipe_items)
        if change.action == "keep":
            return [], self._change_preview(change, before, before), None
        candidate, targeted_items, item_error = self._select_patch_items(
            change,
            recipe_items,
            candidates,
        )
        if item_error:
            return [], None, item_error
        attribute_operations, member_errors = self._slot_attribute_operations(
            change,
            slot,
            planning_context,
        )
        if member_errors:
            return [], None, ";".join(member_errors)
        operations = self._item_operations(change, targeted_items, candidate)
        operations.extend(attribute_operations)
        after = self._after_titles(change, recipe_items, targeted_items, candidate)
        return operations, self._change_preview(change, before, after), None

    def _select_patch_items(
        self,
        change: NaturalLanguageSlotChange,
        recipe_items: list[dict[str, Any]],
        candidates: dict[str, CandidateRecipe],
    ) -> tuple[CandidateRecipe | None, list[dict[str, Any]], str | None]:
        candidate = self._candidate_for_change(change, candidates)
        if change.action in {"add", "replace"} and candidate is None:
            return None, [], f"recipe_not_eligible:{change.recipe_uuid}"
        targeted_items, error = self._target_recipe_items(change, recipe_items)
        return candidate, targeted_items, error

    @staticmethod
    def _recipe_titles(recipe_items: list[dict[str, Any]]) -> list[str]:
        return [MealPlanConversationService._recipe_item_title(item) for item in recipe_items]

    @staticmethod
    def _recipe_item_title(item: dict[str, Any]) -> str:
        return str((item.get("recipe_snapshot") or {}).get("title") or item.get("recipe_uuid"))

    @staticmethod
    def _target_recipe_items(
        change: NaturalLanguageSlotChange,
        recipe_items: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], str | None]:
        if change.action not in {"replace", "remove"}:
            return [], None
        if change.replace_all_recipe_items:
            return recipe_items, None
        if change.item_uuid:
            matches = [item for item in recipe_items if str(item.get("uuid")) == change.item_uuid]
            if len(matches) == 1:
                return matches, None
            return [], f"item_not_found:{change.item_uuid}"
        if len(recipe_items) == 1:
            return recipe_items, None
        if not recipe_items:
            return [], f"recipe_item_not_found:{change.slot_date}:{change.slot_code}"
        return [], f"target_item_required:{change.slot_date}:{change.slot_code}"

    @staticmethod
    def _candidate_for_change(
        change: NaturalLanguageSlotChange,
        candidates: dict[str, CandidateRecipe],
    ) -> CandidateRecipe | None:
        if change.action not in {"add", "replace"}:
            return None
        return candidates.get(change.recipe_uuid or "")

    @staticmethod
    def _recipe_item_payload(candidate: CandidateRecipe) -> dict[str, Any]:
        return {
            "item_type": "recipe",
            "recipe_uuid": candidate.recipe_uuid,
            "recipe_snapshot": candidate.recipe_snapshot,
        }

    @staticmethod
    def _item_operations(
        change: NaturalLanguageSlotChange,
        targeted_items: list[dict[str, Any]],
        candidate: CandidateRecipe | None,
    ) -> list[dict[str, Any]]:
        operations: list[dict[str, Any]] = []
        if change.action in {"replace", "remove"}:
            operations.extend(
                {
                    "op": "remove_item",
                    "slot_date": change.slot_date.isoformat(),
                    "slot_code": change.slot_code,
                    "item_uuid": str(item["uuid"]),
                }
                for item in targeted_items
            )
        if candidate is not None:
            operations.append(
                {
                    "op": "add_item",
                    "slot_date": change.slot_date.isoformat(),
                    "slot_code": change.slot_code,
                    "item": MealPlanConversationService._recipe_item_payload(candidate),
                }
            )
        return operations

    def _slot_attribute_operations(
        self,
        change: NaturalLanguageSlotChange,
        slot: dict[str, Any] | None,
        planning_context: dict[str, Any],
    ) -> tuple[list[dict[str, Any]], list[str]]:
        operations: list[dict[str, Any]] = []
        slot_data = slot or {}
        common = {"slot_date": change.slot_date.isoformat(), "slot_code": change.slot_code}
        if change.headcount is not None and change.headcount != slot_data.get("headcount"):
            operations.append({"op": "set_headcount", **common, "headcount": change.headcount})
        member_ids, member_errors = self._resolve_member_ids(
            change.member_names,
            planning_context,
        )
        if change.member_names and member_ids != list(slot_data.get("member_ids", [])):
            operations.append({"op": "set_members", **common, "member_ids": member_ids})
        return operations, member_errors

    @staticmethod
    def _after_titles(
        change: NaturalLanguageSlotChange,
        recipe_items: list[dict[str, Any]],
        targeted_items: list[dict[str, Any]],
        candidate: CandidateRecipe | None,
    ) -> list[str]:
        before = MealPlanConversationService._recipe_titles(recipe_items)
        if change.action == "add" and candidate:
            return [*before, candidate.title]
        targeted_ids = {str(item.get("uuid")) for item in targeted_items}
        after: list[str] = []
        replacement_added = False
        for item in recipe_items:
            if str(item.get("uuid")) not in targeted_ids:
                after.append(MealPlanConversationService._recipe_item_title(item))
            elif change.action == "replace" and candidate and not replacement_added:
                after.append(candidate.title)
                replacement_added = True
        return after

    @staticmethod
    def _change_preview(
        change: NaturalLanguageSlotChange,
        before: list[str],
        after: list[str],
    ) -> ProposalChange:
        return ProposalChange(
            slot_date=change.slot_date,
            slot_code=change.slot_code,
            action=change.action,
            before=before,
            after=after,
            reason=change.reason,
        )

    def _default_slot_changes(
        self,
        intent: PlanningIntent,
        candidates: tuple[CandidateRecipe, ...],
        date_start: date,
        date_end: date,
        planning_context: dict[str, Any],
    ) -> tuple[list[NaturalLanguageSlotChange], list[str]]:
        preferences = planning_context.get("tenant_preferences", {})
        configured_slots = [item.get("code") for item in preferences.get("meal_slots", []) if item.get("code")]
        slot_codes = tuple(intent.slot_codes or configured_slots or ["lunch", "dinner"])
        total_slots = ((date_end - date_start).days + 1) * len(slot_codes)
        candidate_count = max(len(candidates), 1)
        max_reuse = max(1, (total_slots + candidate_count - 1) // candidate_count)
        proposal = self._planner.propose_week(
            WeekProposalContext(
                date_start=date_start,
                date_end=date_end,
                default_headcount=(
                    intent.default_headcount
                    if intent.default_headcount is not None
                    else 2
                ),
                candidates=candidates,
                recent_recipe_uuids=tuple(planning_context.get("recent_recipe_uuids", [])),
                max_reuse_per_recipe=max_reuse,
                slot_codes=slot_codes,
            )
        )
        changes = [
            NaturalLanguageSlotChange(
                slot_date=slot.slot_date,
                slot_code=slot.slot_code,
                action="add",
                recipe_uuid=slot.suggestion.recipe_uuid,
                headcount=slot.headcount,
                reason=slot.suggestion.reason,
            )
            for slot in proposal.slots
            if slot.suggestion is not None
        ]
        return changes, list(proposal.warnings)

    @staticmethod
    def _merge_tenant_exclusions(
        criteria: PlanningCriteria,
        planning_context: dict[str, Any],
    ) -> PlanningCriteria:
        exclusions = planning_context.get("tenant_preferences", {}).get("exclusions", {})
        return criteria.model_copy(
            update={
                "excluded_ingredient_uuids": list(
                    dict.fromkeys([*criteria.excluded_ingredient_uuids, *map(str, exclusions.get("ingredients", []))])
                ),
                "excluded_groups": list(
                    dict.fromkeys([*criteria.excluded_groups, *map(str, exclusions.get("groups", []))])
                ),
            }
        )

    @staticmethod
    def _matches_criteria(candidate: CandidateRecipe, criteria: PlanningCriteria) -> bool:
        if MealPlanConversationService._has_excluded_reference(candidate, criteria):
            return False
        if MealPlanConversationService._has_excluded_text(candidate, criteria):
            return False
        if not MealPlanConversationService._has_required_text(candidate, criteria):
            return False
        if not MealPlanConversationService._duration_matches(candidate, criteria):
            return False
        if not MealPlanConversationService._difficulty_matches(candidate, criteria):
            return False
        return not criteria.favorites_only or candidate.favorite

    @staticmethod
    def _has_excluded_reference(candidate: CandidateRecipe, criteria: PlanningCriteria) -> bool:
        if candidate.recipe_uuid in criteria.excluded_recipe_uuids:
            return True
        if set(candidate.ingredient_uuids) & set(criteria.excluded_ingredient_uuids):
            return True
        candidate_groups = {value.casefold() for value in candidate.groups}
        excluded_groups = {value.casefold() for value in criteria.excluded_groups}
        return bool(candidate_groups & excluded_groups)

    @staticmethod
    def _has_excluded_text(candidate: CandidateRecipe, criteria: PlanningCriteria) -> bool:
        searchable = MealPlanConversationService._candidate_searchable_text(candidate)
        return any(term.casefold() in searchable for term in criteria.excluded_terms)

    @staticmethod
    def _has_required_text(candidate: CandidateRecipe, criteria: PlanningCriteria) -> bool:
        searchable = MealPlanConversationService._candidate_searchable_text(candidate)
        return all(term.casefold() in searchable for term in criteria.required_terms)

    @staticmethod
    def _candidate_searchable_text(candidate: CandidateRecipe) -> str:
        return " ".join(
            [candidate.title, *candidate.ingredient_names, *candidate.groups, *candidate.tags]
        ).casefold()

    @staticmethod
    def _duration_matches(candidate: CandidateRecipe, criteria: PlanningCriteria) -> bool:
        if criteria.max_duration_min is None:
            return True
        duration = candidate.total_duration_min
        return duration is not None and duration <= criteria.max_duration_min

    @staticmethod
    def _difficulty_matches(candidate: CandidateRecipe, criteria: PlanningCriteria) -> bool:
        if criteria.max_difficulty is None:
            return True
        difficulty = candidate.difficulty
        return difficulty is not None and difficulty <= criteria.max_difficulty

    @staticmethod
    def _resolve_member_ids(
        names: list[str],
        planning_context: dict[str, Any],
    ) -> tuple[list[str], list[str]]:
        if not names:
            return [], []
        members: dict[str, list[str]] = {}
        for item in planning_context.get("household_members", []):
            if item.get("name") and item.get("uuid"):
                members.setdefault(str(item["name"]).casefold(), []).append(str(item["uuid"]))
        resolved: list[str] = []
        errors: list[str] = []
        for name in names:
            matches = members.get(name.casefold(), [])
            if len(matches) == 1:
                resolved.append(matches[0])
            elif matches:
                errors.append(f"member_ambiguous:{name}")
            else:
                errors.append(f"member_not_found:{name}")
        return resolved, errors

    @staticmethod
    def _soft_preference_warnings(criteria: PlanningCriteria) -> list[str]:
        return [f"soft_preference_best_effort:{item}" for item in criteria.soft_preferences]

    async def _fail_run(
        self,
        run: AgentRun,
        started: float,
        conversation_id: str,
        message: str,
        error: str,
    ) -> MealPlanConversationResult:
        result = self._simple_result(
            status="failed",
            conversation_id=conversation_id,
            message=message,
        )
        run.status = "failed"
        run.error = error
        run.output_payload = result.model_dump(mode="json")
        run.duration_ms = round((perf_counter() - started) * 1000)
        await self._agent_runs.update(run)
        return result

    @staticmethod
    def _parse_date(value: Any) -> date | None:
        if isinstance(value, date):
            return value
        if isinstance(value, str) and value:
            return date.fromisoformat(value)
        return None

    @staticmethod
    def _simple_result(
        *,
        status: Literal["clarification_required", "no_change", "failed"],
        conversation_id: str,
        message: str,
        interpretation: str | None = None,
        warnings: list[str] | None = None,
        criteria: PlanningCriteria | None = None,
    ) -> MealPlanConversationResult:
        return MealPlanConversationResult(
            status=status,
            conversation_id=conversation_id,
            message=message,
            interpretation=interpretation,
            warnings=warnings or [],
            criteria=criteria,
        )
