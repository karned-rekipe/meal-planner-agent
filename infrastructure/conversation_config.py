from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path
from typing import Any, Literal

from arclith.infrastructure.secret_factory import build_secret_resolver
from pydantic import BaseModel, ConfigDict, Field, SecretStr

_DEFAULT_PATH = Path(__file__).parent.parent / "config" / "conversation.json"


class LLMSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    provider: Literal["openai", "anthropic"] = "openai"
    model_name: str
    base_url: str | None = None
    api_key: SecretStr


class MCPSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    recipe_url: str = "http://127.0.0.1:8001/mcp"
    meal_planner_url: str = "http://127.0.0.1:8011/mcp"
    timeout_seconds: float = Field(default=120.0, gt=0, le=300)


class ConversationSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    llm: LLMSettings
    mcp: MCPSettings = Field(default_factory=MCPSettings)


def _read_config(path: Path = _DEFAULT_PATH) -> dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def load_mcp_settings(path: Path = _DEFAULT_PATH) -> MCPSettings:
    data = _read_config(path).get("mcp", {})
    overrides = {
        "recipe_url": os.getenv("MEAL_PLANNER_AGENT_RECIPE_MCP_URL"),
        "meal_planner_url": os.getenv("MEAL_PLANNER_AGENT_PLANNING_MCP_URL"),
        "timeout_seconds": os.getenv("MEAL_PLANNER_AGENT_MCP_TIMEOUT_SECONDS"),
    }
    data.update({key: value for key, value in overrides.items() if value not in (None, "")})
    return MCPSettings.model_validate(data)


def load_llm_settings(path: Path = _DEFAULT_PATH) -> LLMSettings:
    data = _read_config(path)
    resolved = deepcopy(data)
    resolver = build_secret_resolver(resolved)
    mappings = (resolved.get("secrets") or {}).get("mappings") or {}
    secret_key = mappings.get("llm.api_key")
    if resolver is not None and secret_key:
        value = resolver.get("llm.api_key", secret_key)
        if value:
            resolved.setdefault("llm", {})["api_key"] = value

    llm = resolved.get("llm", {})
    llm_overrides = {
        "provider": os.getenv("MEAL_PLANNER_AGENT_LLM_PROVIDER"),
        "model_name": os.getenv("MEAL_PLANNER_AGENT_LLM_MODEL"),
        "base_url": os.getenv("MEAL_PLANNER_AGENT_LLM_BASE_URL"),
    }
    llm.update({key: value for key, value in llm_overrides.items() if value not in (None, "")})
    settings = LLMSettings.model_validate(llm)
    if not settings.api_key.get_secret_value():
        raise RuntimeError(
            "Secret LLM indisponible pour meal-planner-agent; vérifiez Vault "
            "rekipe/meal-planner-agent/openai"
        )
    return settings
