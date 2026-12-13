from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any, cast

from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIModelProfile, OpenAIResponsesModel
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.providers.openai import OpenAIProvider

from domain.errors import PlanningInterpretationUnavailable
from domain.models.conversation import (
    ConversationInterpretationContext,
    PlanningIntent,
    candidate_to_prompt_data,
)
from domain.ports.output.planning_interpreter import PlanningInterpreter
from infrastructure.conversation_config import LLMSettings, load_llm_settings

_SYSTEM_PROMPT = """
Tu es l'interpréteur conversationnel du planificateur de repas Rekipe.
Tu ne modifies jamais de données : tu produis uniquement un PlanningIntent structuré.

Règles impératives :
- Réponds en français dans les champs textuels.
- N'invente jamais un UUID de recette, de plan, de membre ou d'item. Utilise uniquement le contexte JSON.
- Résous les dates relatives à partir de today. Si la période reste ambiguë, utilise intent=clarify.
- Une période peut durer de 1 à 31 jours et n'est pas forcément une semaine.
- Distingue les contraintes strictes des préférences souples.
- Toute contrainte stricte doit être traduite dans un champ vérifiable : excluded_* pour « sans/éviter »,
  required_terms pour un type ou tag requis, max_duration_min, max_difficulty ou favorites_only. Ne la place
  jamais seulement dans strict_constraints. Si les données candidates ne permettent pas cette vérification,
  ajoute-la à unsupported_criteria. Par exemple, « végétarien » exige le terme ou tag correspondant dans la
  candidate ; ne déduis pas qu'une recette est végétarienne par intuition.
- Place toute demande non supportée dans unsupported_criteria au lieu de prétendre l'avoir appliquée.
- Respecte les exclusions et préférences configurées du tenant.
- intent=create signifie toujours « préparer une proposition de création », jamais écrire immédiatement.
  Utilise-le aussi lorsque l'utilisateur demande explicitement une proposition ou rappelle qu'il confirmera ensuite.
  Fournis la période. Tu peux fournir des slot_changes ; si tu les omets, le moteur déterministe choisira les
  recettes et complètera les créneaux demandés. Une demande de choix automatique ne requiert pas de clarification.
- Pour modifier un plan, utilise intent=modify et décris uniquement les créneaux touchés.
- Pour retirer ou remplacer un élément précis, reprends son item_uuid depuis le plan courant. Ne cible jamais
  implicitement toutes les recettes d'un créneau qui en contient plusieurs.
- Utilise replace_all_recipe_items=true uniquement lorsque l'utilisateur demande explicitement de remplacer
  tout le repas. Si la cible reste ambiguë, utilise intent=clarify.
- Représente un déplacement ou un échange par l'état final des éléments concernés avec des actions replace.
- Utilise keep pour les créneaux explicitement conservés ; ils ne seront pas écrits.
- Utilise no_change lorsque la demande ne change réellement rien.
- Si plusieurs plans ou créneaux sont possibles et que le contexte ne permet pas de choisir, demande une
  clarification ciblée.
- La confirmation et l'annulation sont gérées hors LLM : ne les transforme jamais en écriture, en critère non
  supporté, en avertissement, ni en motif de clarification.
""".strip()

_LOCAL_PROFILE = OpenAIModelProfile(
    default_structured_output_mode="prompted",
    openai_chat_send_back_thinking_parts=False,
)

_CREDIT_CODES = frozenset({"credit_balance_exhausted", "insufficient_quota"})
_PROMPT_EXCLUDED_FIELDS = frozenset(
    {
        "avatar_data",
        "created_at",
        "created_by",
        "deleted_at",
        "deleted_by",
        "is_deleted",
        "updated_at",
        "updated_by",
    }
)


def _compact_prompt_value(value: Any) -> Any:
    """Remove storage metadata and embedded binaries from data sent to the LLM."""
    if isinstance(value, dict):
        return {
            key: _compact_prompt_value(item)
            for key, item in value.items()
            if key not in _PROMPT_EXCLUDED_FIELDS
            and not (isinstance(item, str) and item.startswith("data:"))
        }
    if isinstance(value, list):
        return [_compact_prompt_value(item) for item in value]
    return value


def _prompt_payload(context: ConversationInterpretationContext) -> dict[str, Any]:
    payload = context.model_dump(mode="json", exclude={"candidates"})
    payload["candidates"] = [candidate_to_prompt_data(item) for item in context.candidates]
    return _compact_prompt_value(payload)


def _build_model(settings: LLMSettings):
    api_key = settings.api_key.get_secret_value()
    if settings.provider == "anthropic":
        return AnthropicModel(
            settings.model_name,
            provider=AnthropicProvider(api_key=api_key),
        )
    provider = OpenAIProvider(base_url=settings.base_url, api_key=api_key)
    if settings.base_url:
        return OpenAIChatModel(
            settings.model_name,
            provider=provider,
            profile=_LOCAL_PROFILE,
        )
    return OpenAIResponsesModel(settings.model_name, provider=provider)


def _is_credit_exhausted(exc: ModelHTTPError) -> bool:
    if exc.status_code != 429 or not isinstance(exc.body, Mapping):
        return False
    body = exc.body.get("error", exc.body)
    if not isinstance(body, Mapping):
        return False
    return any(body.get(key) in _CREDIT_CODES for key in ("code", "type"))


class PydanticAIPlanningInterpreter(PlanningInterpreter):
    """Lazy LLM adapter so service startup never requires reading a secret."""

    def __init__(self, settings_loader: Callable[[], LLMSettings] = load_llm_settings) -> None:
        self._settings_loader = settings_loader
        self._agent: Agent[None, PlanningIntent] | None = None

    def _get_agent(self) -> Agent[None, PlanningIntent]:
        if self._agent is None:
            self._agent = cast(
                Agent[None, PlanningIntent],
                Agent(
                    _build_model(self._settings_loader()),
                    output_type=PlanningIntent,
                    system_prompt=_SYSTEM_PROMPT,
                    retries=2,
                ),
            )
        return self._agent

    async def interpret(self, context: ConversationInterpretationContext) -> PlanningIntent:
        payload = _prompt_payload(context)
        prompt = (
            "Interprète la demande suivante à partir du contexte courant. "
            "Ne retourne que le résultat structuré demandé.\n\n"
            f"CONTEXTE JSON:\n{json.dumps(payload, ensure_ascii=False)}"
        )
        try:
            result = await self._get_agent().run(prompt)
        except ModelHTTPError as exc:
            reason = "crédit fournisseur indisponible" if _is_credit_exhausted(exc) else "fournisseur indisponible"
            raise PlanningInterpretationUnavailable(reason) from exc
        except Exception as exc:
            raise PlanningInterpretationUnavailable("interprétation temporairement indisponible") from exc
        return result.output
