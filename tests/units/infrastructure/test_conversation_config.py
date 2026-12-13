from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from infrastructure.conversation_config import load_llm_settings, load_mcp_settings


def _write_config(tmp_path, *, api_key: str = "", resolver: str = "vault"):
    path = tmp_path / "conversation.json"
    path.write_text(
        json.dumps(
            {
                "llm": {
                    "provider": "openai",
                    "model_name": "model-default",
                    "base_url": None,
                    "api_key": api_key,
                },
                "mcp": {
                    "recipe_url": "http://recipe/mcp",
                    "meal_planner_url": "http://planning/mcp",
                    "timeout_seconds": 10,
                },
                "secrets": {
                    "resolver": resolver,
                    "mappings": {"llm.api_key": "rekipe/meal-planner-agent/openai"},
                },
            }
        ),
        encoding="utf-8",
    )
    return path


def test_load_mcp_settings_applies_environment_overrides(tmp_path, monkeypatch):
    path = _write_config(tmp_path)
    monkeypatch.setenv("MEAL_PLANNER_AGENT_RECIPE_MCP_URL", "http://recipe-override/mcp")
    monkeypatch.setenv("MEAL_PLANNER_AGENT_PLANNING_MCP_URL", "http://planning-override/mcp")
    monkeypatch.setenv("MEAL_PLANNER_AGENT_MCP_TIMEOUT_SECONDS", "42")

    result = load_mcp_settings(path)

    assert result.recipe_url == "http://recipe-override/mcp"
    assert result.meal_planner_url == "http://planning-override/mcp"
    assert result.timeout_seconds == 42


def test_load_llm_settings_reads_secret_without_exposing_it(tmp_path, monkeypatch):
    path = _write_config(tmp_path)
    resolver = type("Resolver", (), {"get": lambda self, field, key: "secret-value"})()
    monkeypatch.setenv("MEAL_PLANNER_AGENT_LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("MEAL_PLANNER_AGENT_LLM_MODEL", "model-override")
    monkeypatch.setenv("MEAL_PLANNER_AGENT_LLM_BASE_URL", "http://provider.test/v1")

    with patch("infrastructure.conversation_config.build_secret_resolver", return_value=resolver):
        result = load_llm_settings(path)

    assert result.provider == "anthropic"
    assert result.model_name == "model-override"
    assert result.base_url == "http://provider.test/v1"
    assert result.api_key.get_secret_value() == "secret-value"


def test_load_llm_settings_accepts_inline_value_for_test_configuration(tmp_path):
    path = _write_config(tmp_path, api_key="test-only", resolver="none")

    with patch("infrastructure.conversation_config.build_secret_resolver", return_value=None):
        result = load_llm_settings(path)

    assert result.api_key.get_secret_value() == "test-only"


def test_load_llm_settings_fails_when_secret_is_empty(tmp_path):
    path = _write_config(tmp_path)
    resolver = type("Resolver", (), {"get": lambda self, field, key: ""})()

    with (
        patch("infrastructure.conversation_config.build_secret_resolver", return_value=resolver),
        pytest.raises(RuntimeError, match="rekipe/meal-planner-agent/openai"),
    ):
        load_llm_settings(path)
