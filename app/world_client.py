"""MCP Streamable HTTP client with runtime inputSchema discovery for Sim Hours worlds."""

from __future__ import annotations

import asyncio
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

logger = logging.getLogger("operator.world")

_LOCAL_DUMMY_HOSTS = ("sandbox.local", "world.example", "://w/", "://localhost/none")
_EXEC = ThreadPoolExecutor(max_workers=6)


class WorldClient:
    def __init__(self, mcp_url: str | None = None, operator_token: str | None = None) -> None:
        self.mcp_url = (mcp_url or "").strip()
        self.operator_token = (operator_token or "").strip()
        self.schemas: dict[str, dict[str, Any]] = {}

    def configured(self) -> bool:
        if not self.mcp_url.startswith(("http://", "https://")):
            return False
        return not any(h in self.mcp_url for h in _LOCAL_DUMMY_HOSTS)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.operator_token}"} if self.operator_token else {}

    @staticmethod
    def _decode_result(result: Any) -> Any:
        data = getattr(result, "data", None)
        if data is None and getattr(result, "content", None):
            first = result.content[0]
            text = getattr(first, "text", None)
            if isinstance(text, str):
                try:
                    data = json.loads(text)
                except Exception:
                    data = text
            else:
                data = [getattr(c, "text", str(c)) for c in result.content]
        # Sim Hours wraps tool results in {"ok": true, "data": ...} and sometimes {"response": ...}
        for _ in range(3):
            if isinstance(data, dict) and "ok" in data and "data" in data and isinstance(data["data"], (dict, list)):
                data = data["data"]
            elif isinstance(data, dict) and "response" in data and isinstance(data["response"], dict) and "status" in data:
                data = data["response"]
            else:
                break
        return data

    async def list_tools_async(self) -> dict[str, dict[str, Any]]:
        if not self.configured():
            return {}
        transport = StreamableHttpTransport(url=self.mcp_url, headers=self._headers())
        try:
            async with Client(transport) as client:
                tools = await client.list_tools()
                out: dict[str, dict[str, Any]] = {}
                for t in tools:
                    name = getattr(t, "name", "")
                    schema = getattr(t, "input_schema", None) or getattr(t, "inputSchema", None) or {}
                    if name:
                        out[name] = schema
                self.schemas = out
                return out
        except Exception as exc:
            logger.warning("world list_tools failed: %s", exc)
            return {}

    def discover_tools_sync(self, timeout_s: float = 12.0) -> dict[str, dict[str, Any]]:
        if not self.configured():
            return {}
        fut = _EXEC.submit(asyncio.run, self.list_tools_async())
        try:
            return fut.result(timeout=timeout_s)
        except Exception as exc:
            logger.warning("world discover_tools timed out/failed: %s", exc)
            return {}

    async def call_tool(self, tool_name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.configured():
            return {"ok": False, "skipped": True, "reason": "No live world MCP URL configured."}
        transport = StreamableHttpTransport(url=self.mcp_url, headers=self._headers())
        try:
            async with Client(transport) as client:
                result = await client.call_tool(tool_name, args or {})
                return {"ok": True, "tool": tool_name, "data": self._decode_result(result)}
        except Exception as exc:
            logger.warning("world tool %s failed: %s", tool_name, exc)
            return {"ok": False, "tool": tool_name, "error": str(exc)}

    def call_sync(self, tool_name: str, args: dict[str, Any] | None = None, timeout_s: float = 12.0) -> dict[str, Any]:
        if not self.configured():
            return {"ok": False, "skipped": True, "reason": "No live world MCP URL configured."}
        fut = _EXEC.submit(asyncio.run, self.call_tool(tool_name, args))
        try:
            return fut.result(timeout=timeout_s)
        except Exception as exc:
            logger.warning("world tool %s timed out/failed: %s", tool_name, exc)
            return {"ok": False, "tool": tool_name, "error": str(exc)}

    def smart_call(self, tool_name: str, candidates: dict[str, Any], timeout_s: float = 12.0) -> dict[str, Any]:
        """Match candidate keys to the tool's discovered inputSchema so no unexpected args fail."""
        if not self.configured():
            return {"ok": False, "skipped": True}
        if not self.schemas:
            self.discover_tools_sync(timeout_s=timeout_s)
        schema = self.schemas.get(tool_name)
        if not schema or not isinstance(schema.get("properties"), dict):
            return self.call_sync(tool_name, candidates, timeout_s=timeout_s)
        props = schema["properties"]
        filtered = {k: v for k, v in candidates.items() if k in props and v is not None}
        return self.call_sync(tool_name, filtered, timeout_s=timeout_s)
