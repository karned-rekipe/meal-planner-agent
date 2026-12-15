import ast
import json
import os
from pathlib import Path

os.environ.setdefault("OPENAI_API_KEY", "test-openai-key")

from main import app

ROOT = Path(__file__).parents[2]
POLICY = json.loads((ROOT / "security" / "surface-policy.json").read_text())


def test_rest_inventory_is_classified_exactly_once() -> None:
    actual = {
        (method, route.path)
        for route in app.routes
        for method in (getattr(route, "methods", None) or set())
        if method not in {"HEAD", "OPTIONS"}
    }
    expected = {(item["method"], item["path"]) for item in POLICY["rest"]}

    assert POLICY["default"] == "deny"
    assert len(expected) == len(POLICY["rest"])
    assert actual == expected


def test_mcp_tool_inventory_is_classified_exactly_once() -> None:
    actual: set[str] = set()
    for path in (ROOT / "adapters" / "input" / "fastmcp").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if any(".tool" in ast.unparse(item) for item in node.decorator_list):
                actual.add(node.name)
    expected = {item["tool"] for item in POLICY["mcp"]}

    assert len(expected) == len(POLICY["mcp"])
    assert actual == expected
    assert all(item["scope"] == "planning-agent:invoke" for item in POLICY["mcp"])
