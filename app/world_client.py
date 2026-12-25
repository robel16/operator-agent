"""Lightweight MCP Streamable HTTP client for calling world.mcp_url with operator_token."""

from __future__ import annotations

import logging
from typing import Any

from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

logger = logging.getLogger("operator.world")


class WorldClient:
    def __init__(self, mcp_url: str | None = None, operator_token: str | None = None) -> None:
        self.mcp_url = (mcp_url or "").strip()
        self.operator_token = (operator_token or "").strip()

    def configured(self) -> bool:
        return self.mcp_url.startswith(("http://", "https://"))

    async def call_tool(self, tool_name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.configured():
            return {"ok": False, "skipped": True, "reason": "No live world MCP URL configured."}
        headers = {"Authorization": f"Bearer {self.operator_token}"} if self.operator_token else {}
        transport = StreamableHttpTransport(url=self.mcp_url, headers=headers)
        try:
            async with Client(transport) as client:
                result = await client.call_tool(tool_name, args or {})
                data = getattr(result, "data", None)
                if data is None and getattr(result, "content", None):
                    data = [getattr(c, "text", str(c)) for c in result.content]
                return {"ok": True, "tool": tool_name, "data": data}
        except Exception as exc:
            logger.warning("world tool %s failed: %s", tool_name, exc)
            return {"ok": False, "tool": tool_name, "error": str(exc)}
