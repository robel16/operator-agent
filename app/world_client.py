"""Persistent HTTP JSON-RPC MCP client with runtime inputSchema discovery for Sim Hours worlds."""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any

import httpx

logger = logging.getLogger("operator.world")

_LOCAL_DUMMY_HOSTS = ("sandbox.local", "world.example", "://w/", "://localhost/none")


class WorldClient:
    def __init__(self, mcp_url: str | None = None, operator_token: str | None = None) -> None:
        self.mcp_url = (mcp_url or "").strip().rstrip("/")
        self.operator_token = (operator_token or "").strip()
        self.schemas: dict[str, dict[str, Any]] = {}
        self._rpc_id = 0
        self._lock = threading.Lock()
        self._client: httpx.Client | None = None

    def configured(self) -> bool:
        if not self.mcp_url.startswith(("http://", "https://")):
            return False
        return not any(h in self.mcp_url for h in _LOCAL_DUMMY_HOSTS)

    def _headers(self) -> dict[str, str]:
        h = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.operator_token:
            h["Authorization"] = f"Bearer {self.operator_token}"
        return h

    def _get_client(self, timeout_s: float) -> httpx.Client:
        if self._client is None or self._client.is_closed:
            self._client = httpx.Client(
                http2=False,
                limits=httpx.Limits(keepalive_expiry=30.0),
                timeout=httpx.Timeout(timeout_s, connect=10.0, read=timeout_s, write=10.0),
            )
        return self._client

    def _reset_client(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None

    def _post_rpc(self, method: str, params: dict[str, Any], timeout_s: float) -> dict[str, Any]:
        with self._lock:
            self._rpc_id += 1
            rpc_id = self._rpc_id
            payload = {"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params}
            timeout = httpx.Timeout(timeout_s, connect=10.0, read=timeout_s, write=10.0)
            try:
                resp = self._get_client(timeout_s).post(self.mcp_url, json=payload, headers=self._headers(), timeout=timeout)
                resp.raise_for_status()
            except Exception:
                self._reset_client()
                raise
        ctype = resp.headers.get("content-type", "")
        if "text/event-stream" in ctype or resp.text.lstrip().startswith("data:"):
            for line in resp.text.splitlines():
                if line.startswith("data:"):
                    raw = line[5:].strip()
                    if raw:
                        return json.loads(raw)
        return resp.json()

    @staticmethod
    def _decode_result(result: Any) -> Any:
        data = result
        if isinstance(result, dict):
            if isinstance(result.get("structuredContent"), dict):
                data = result["structuredContent"]
            elif isinstance(result.get("content"), list) and result["content"]:
                first = result["content"][0]
                text = first.get("text") if isinstance(first, dict) else getattr(first, "text", None)
                if isinstance(text, str):
                    try:
                        data = json.loads(text)
                    except Exception:
                        data = text
        elif hasattr(result, "data") or hasattr(result, "content"):
            data = getattr(result, "data", None)
            if data is None and getattr(result, "content", None):
                first = result.content[0]
                text = getattr(first, "text", None)
                if isinstance(text, str):
                    try:
                        data = json.loads(text)
                    except Exception:
                        data = text
        for _ in range(4):
            if not isinstance(data, dict):
                break
            if isinstance(data.get("data"), (dict, list)) and ("ok" in data or len(data) <= 2):
                data = data["data"]
            elif isinstance(data.get("response"), dict):
                data = data["response"]
            else:
                break
        return data

    def discover_tools_sync(self, timeout_s: float = 15.0, retries: int = 3) -> dict[str, dict[str, Any]]:
        if not self.configured():
            return {}
        for attempt in range(max(1, retries)):
            try:
                rpc = self._post_rpc("tools/list", {}, timeout_s)
                tools = (rpc.get("result") or {}).get("tools") or []
                out: dict[str, dict[str, Any]] = {}
                for t in tools:
                    if not isinstance(t, dict):
                        continue
                    name = str(t.get("name") or "")
                    schema = t.get("inputSchema") or t.get("input_schema") or {}
                    if name:
                        out[name] = schema
                if out:
                    self.schemas = out
                    return out
                logger.warning("world discover_tools returned empty tool list (attempt %d/%d)", attempt + 1, retries)
            except Exception as exc:
                logger.warning("world discover_tools failed (attempt %d/%d): %s", attempt + 1, retries, exc)
            if attempt + 1 < retries:
                time.sleep(0.3 * (attempt + 1))
        return {}

    def call_sync(self, tool_name: str, args: dict[str, Any] | None = None, timeout_s: float = 20.0, retries: int = 2) -> dict[str, Any]:
        if not self.configured():
            return {"ok": False, "skipped": True, "reason": "No live world MCP URL configured."}
        last: dict[str, Any] = {"ok": False, "tool": tool_name, "error": "uncalled"}
        for attempt in range(max(1, retries)):
            try:
                rpc = self._post_rpc("tools/call", {"name": tool_name, "arguments": args or {}}, timeout_s)
                if "error" in rpc:
                    err_obj = rpc["error"]
                    msg = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
                    last = {"ok": False, "tool": tool_name, "error": msg}
                else:
                    decoded = self._decode_result(rpc.get("result") or {})
                    res: dict[str, Any] = {"ok": True, "tool": tool_name, "data": decoded}
                    if isinstance(decoded, dict):
                        if decoded.get("error"):
                            res["ok"] = False
                            res["error"] = decoded.get("error")
                        if decoded.get("status") is not None:
                            res["status"] = decoded.get("status")
                    if not res.get("error"):
                        return res
                    last = res
                    err = str(res.get("error") or "").lower()
                    st = res.get("status")
                    if err not in ("service_unavailable", "unavailable", "rate_limited") and st not in (502, 503, 504) and "timed out" not in err and "timeout" not in err:
                        return res
            except Exception as exc:
                logger.warning("world tool %s failed (attempt %d): %s", tool_name, attempt + 1, exc)
                last = {"ok": False, "tool": tool_name, "error": str(exc)}
            if attempt + 1 < retries:
                time.sleep(0.25 * (attempt + 1))
        return last

    def smart_call(self, tool_name: str, candidates: dict[str, Any], timeout_s: float = 20.0, retries: int = 2) -> dict[str, Any]:
        """Match candidate keys to the tool's discovered inputSchema so no unexpected args fail."""
        if not self.configured():
            return {"ok": False, "skipped": True}
        if not self.schemas:
            self.discover_tools_sync(timeout_s=timeout_s)
        schema = self.schemas.get(tool_name)
        if not schema or not isinstance(schema.get("properties"), dict):
            return self.call_sync(tool_name, candidates, timeout_s=timeout_s, retries=retries)
        props = schema["properties"]
        filtered = {k: v for k, v in candidates.items() if k in props and v is not None}
        return self.call_sync(tool_name, filtered, timeout_s=timeout_s, retries=retries)
