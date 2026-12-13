from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from pydantic import SecretStr
from pydantic_ai.exceptions import ModelHTTPError

from adapters.output.llm.pydantic_ai_planning_interpreter import (
    _SYSTEM_PROMPT,
    PydanticAIPlanningInterpreter,
    _build_model,
    _is_credit_exhausted,
    _prompt_payload,
)
from domain.errors import PlanningInterpretationUnavailable
from domain.models.conversation import ConversationInterpretationContext, PlanningIntent
from domain.models.planner_agent import CandidateRecipe
from infrastructure.conversation_config import LLMSettings


def _settings(provider="openai", base_url=None):
    return LLMSettings(
        provider=provider,
        model_name="model-a",
        base_url=base_url,
        api_key=SecretStr("secret"),
    )


def _context():
    return ConversationInterpretationContext(
        message="Planifie demain",
        today=date(2026, 12, 13),
        candidates=[
            CandidateRecipe(
                recipe_uuid="recipe-a",
                title="Soupe",
                season_months=(12,),
                ingredient_names=("Poireau",),
            )
        ],
    )


def test_prompt_payload_omits_embedded_binaries_and_storage_metadata():
    context = _context().model_copy(
        update={
            "household_members": [
                {
                    "uuid": "member-a",
                    "name": "Alice",
                    "version": 3,
                    "avatar_data": "data:image/webp;base64,very-large-payload",
                    "created_at": "2026-12-13T00:00:00Z",
                }
            ],
            "tenant_preferences": {
                "uuid": "preferences-a",
                "updated_by": "internal-user",
                "nested": {"image": "data:image/png;base64,another-payload"},
            },
        }
    )

    payload = _prompt_payload(context)

    assert payload["household_members"] == [
        {"uuid": "member-a", "name": "Alice", "version": 3}
    ]
    assert payload["tenant_preferences"] == {
        "uuid": "preferences-a",
        "nested": {},
    }
    assert payload["candidates"][0]["recipe_uuid"] == "recipe-a"


def test_build_model_selects_anthropic_provider():
    with (
        patch("adapters.output.llm.pydantic_ai_planning_interpreter.AnthropicProvider", return_value="provider") as provider,
        patch("adapters.output.llm.pydantic_ai_planning_interpreter.AnthropicModel", return_value="model") as model,
    ):
        result = _build_model(_settings(provider="anthropic"))

    assert result == "model"
    provider.assert_called_once_with(api_key="secret")
    model.assert_called_once_with("model-a", provider="provider")


def test_build_model_selects_openai_responses_by_default():
    with (
        patch("adapters.output.llm.pydantic_ai_planning_interpreter.OpenAIProvider", return_value="provider") as provider,
        patch("adapters.output.llm.pydantic_ai_planning_interpreter.OpenAIResponsesModel", return_value="model") as model,
    ):
        result = _build_model(_settings())

    assert result == "model"
    provider.assert_called_once_with(base_url=None, api_key="secret")
    model.assert_called_once_with("model-a", provider="provider")


def test_build_model_selects_chat_model_for_compatible_endpoint():
    with (
        patch("adapters.output.llm.pydantic_ai_planning_interpreter.OpenAIProvider", return_value="provider"),
        patch("adapters.output.llm.pydantic_ai_planning_interpreter.OpenAIChatModel", return_value="model") as model,
    ):
        result = _build_model(_settings(base_url="http://local/v1"))

    assert result == "model"
    assert model.call_args.args == ("model-a",)
    assert model.call_args.kwargs["provider"] == "provider"


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ModelHTTPError(429, "model", {"error": {"code": "insufficient_quota"}}), True),
        (ModelHTTPError(429, "model", {"type": "credit_balance_exhausted"}), True),
        (ModelHTTPError(429, "model", {"error": "invalid"}), False),
        (ModelHTTPError(500, "model", {"code": "insufficient_quota"}), False),
        (ModelHTTPError(429, "model", None), False),
    ],
)
def test_credit_exhaustion_detection(error, expected):
    assert _is_credit_exhausted(error) is expected


async def test_interpreter_builds_candidate_prompt_and_reuses_agent():
    output = PlanningIntent(intent="no_change", interpretation="rien")
    agent = SimpleNamespace(run=AsyncMock(return_value=SimpleNamespace(output=output)))
    interpreter = PydanticAIPlanningInterpreter(lambda: _settings())
    interpreter._agent = agent

    first = await interpreter.interpret(_context())
    second = await interpreter.interpret(_context())

    assert first == output
    assert second == output
    prompt = agent.run.await_args_list[0].args[0]
    assert '"recipe_uuid": "recipe-a"' in prompt
    assert '"title": "Soupe"' in prompt
    assert "Planifie demain" in prompt


def test_system_prompt_distinguishes_proposal_from_immediate_write():
    assert "préparer une proposition de création" in _SYSTEM_PROMPT
    assert "Une demande de choix automatique ne requiert pas de clarification" in _SYSTEM_PROMPT
    assert "en critère non\n  supporté" in _SYSTEM_PROMPT


def test_interpreter_builds_lazy_agent_once():
    interpreter = PydanticAIPlanningInterpreter(lambda: _settings())
    created = Mock()
    with (
        patch("adapters.output.llm.pydantic_ai_planning_interpreter._build_model", return_value="model") as build,
        patch("adapters.output.llm.pydantic_ai_planning_interpreter.Agent", return_value=created) as agent_factory,
    ):
        assert interpreter._get_agent() is created
        assert interpreter._get_agent() is created

    build.assert_called_once()
    agent_factory.assert_called_once()


@pytest.mark.parametrize(
    ("exc", "message"),
    [
        (ModelHTTPError(429, "model", {"error": {"code": "insufficient_quota"}}), "crédit"),
        (ModelHTTPError(503, "model", {}), "fournisseur"),
        (ValueError("raw provider detail"), "temporairement"),
    ],
)
async def test_interpreter_maps_provider_errors_without_raw_details(exc, message):
    agent = SimpleNamespace(run=AsyncMock(side_effect=exc))
    interpreter = PydanticAIPlanningInterpreter(lambda: _settings())
    interpreter._agent = agent

    with pytest.raises(PlanningInterpretationUnavailable, match=message) as raised:
        await interpreter.interpret(_context())

    assert "raw provider detail" not in str(raised.value)
