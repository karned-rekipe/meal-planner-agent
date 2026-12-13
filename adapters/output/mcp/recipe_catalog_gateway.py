from __future__ import annotations

from typing import Any

from adapters.output.mcp.client import FastMCPToolClient
from domain.models.conversation import InvocationContext
from domain.models.planner_agent import CandidateRecipe
from domain.ports.output.recipe_catalog import RecipeCatalog


def _ingredient_data(recipe: dict[str, Any]) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], float | None]:
    ingredients = [item for item in recipe.get("ingredients", []) if isinstance(item, dict)]
    return (
        _present_values(ingredients, "ingredient_uuid"),
        _present_values(ingredients, "name"),
        _ingredient_groups(ingredients),
        _average_green_score(ingredients),
    )


def _present_values(items: list[dict[str, Any]], key: str) -> tuple[str, ...]:
    return tuple(str(item[key]) for item in items if item.get(key))


def _ingredient_groups(ingredients: list[dict[str, Any]]) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            str(group["name"])
            for item in ingredients
            if isinstance((group := item.get("group")), dict) and group.get("name")
        )
    )


def _average_green_score(ingredients: list[dict[str, Any]]) -> float | None:
    scores = [float(item["green_score"]) for item in ingredients if item.get("green_score") is not None]
    return round(sum(scores) / len(scores), 2) if scores else None


def _season_months(recipe: dict[str, Any]) -> tuple[int, ...]:
    seasonality = recipe.get("season_months") or {}
    if isinstance(seasonality, dict):
        return tuple(sorted(int(month) for month, score in seasonality.items() if float(score) > 0))
    return tuple(int(month) for month in seasonality)


def _total_duration(recipe: dict[str, Any]) -> int | None:
    durations = [
        int(step["total_time"])
        for step in recipe.get("steps", [])
        if isinstance(step, dict) and step.get("total_time") is not None
    ]
    return sum(durations) if durations else None


def _tag_names(recipe: dict[str, Any]) -> tuple[str, ...]:
    return tuple(
        str(tag["name"])
        for tag in recipe.get("tags", [])
        if isinstance(tag, dict) and tag.get("name")
    )


class FastMCPRecipeCatalog(RecipeCatalog):
    def __init__(self, client: FastMCPToolClient) -> None:
        self._client = client

    async def list_meal_planner_candidates(
        self,
        invocation: InvocationContext,
    ) -> tuple[CandidateRecipe, ...]:
        payload = await self._client.call(
            "list_recipes",
            {"meal_planner_eligible": True, "offset": 0, "limit": 200},
            invocation,
        )
        if not isinstance(payload, list):
            return ()
        return tuple(self._to_candidate(item) for item in payload if isinstance(item, dict))

    @staticmethod
    def _to_candidate(recipe: dict[str, Any]) -> CandidateRecipe:
        ingredient_uuids, ingredient_names, groups, green_score = _ingredient_data(recipe)
        return CandidateRecipe(
            recipe_uuid=str(recipe.get("uuid", "")),
            title=str(recipe.get("name", "")),
            season_months=_season_months(recipe),
            ingredient_uuids=ingredient_uuids,
            ingredient_names=ingredient_names,
            groups=groups,
            green_score=green_score,
            total_duration_min=_total_duration(recipe),
            difficulty=recipe.get("difficulty"),
            favorite=bool(recipe.get("favorite", False)),
            tags=_tag_names(recipe),
        )
