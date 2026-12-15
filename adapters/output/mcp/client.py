from __future__ import annotations

import json
from typing import Any

import fastmcp
from fastmcp.client.transports import StreamableHttpTransport
from pydantic import BaseModel

from domain.models.conversation import InvocationContext


def _plain_data(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return _plain_data(value.model_dump(mode="json"))
    if isinstance(value, dict):
        return {key: _plain_data(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_data(item) for item in value]
    return value


class FastMCPToolClient:
    """Small per-call MCP client with a strict identity-header allowlist and no write retry."""

    def __init__(self, url: str, timeout_seconds: float = 120.0) -> None:
        self._url = url
        self._timeout_seconds = timeout_seconds

    async def call(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        invocation: InvocationContext,
    ) -> Any:
        headers: dict[str, str] = {}
        if invocation.authorization:
            headers["Authorization"] = invocation.authorization
        if invocation.tenant_id:
            headers["X-Rekipe-Tenant-Id"] = invocation.tenant_id
        if invocation.request_id:
            headers["X-Request-ID"] = invocation.request_id

        transport = StreamableHttpTransport(self._url, headers=headers)
        async with fastmcp.Client(transport, timeout=self._timeout_seconds) as client:
            result = await client.call_tool(tool_name, arguments, timeout=self._timeout_seconds)

        if result.structured_content:
            if set(result.structured_content) == {"result"}:
                return _plain_data(result.structured_content["result"])
            return _plain_data(result.structured_content)
        if result.data is not None:
            return _plain_data(result.data)
        for block in result.content:
            text = getattr(block, "text", None)
            if text:
                return json.loads(text)
        return None
