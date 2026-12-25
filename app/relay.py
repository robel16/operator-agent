"""Outbound relay transport for running operator@1.0.0 behind NAT with auto-reconnect."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any

from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from app.config import RELAY_KEY, RELAY_URL
from app.server import runtime

logger = logging.getLogger("operator.relay")


def _extract_payload(raw: Any) -> dict[str, Any] | None:
    """Safely extract message dict from FastMCP CallToolResult across versions."""
    data = getattr(raw, "data", None)
    if data is None and getattr(raw, "content", None):
        first = raw.content[0]
        data = getattr(first, "text", None)
    if data is None:
        return None
    if isinstance(data, str):
        data = data.strip()
        if not data or data in {"null", "None", "{}"}:
            return None
        data = json.loads(data)
    if not isinstance(data, dict):
        return None
    if "item" in data:
        item = data["item"]
        if not isinstance(item, dict):
            return None
        data = item
    elif "message" in data and isinstance(data["message"], dict) and "tool" not in data:
        data = data["message"]
    if not data or not data.get("message_id"):
        return None
    return data


def _dispatch(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    if tool_name == "describe":
        return runtime.describe()
    if tool_name == "start_session":
        return runtime.start_session(**args)
    if tool_name == "deliver":
        return runtime.deliver(**args)
    if tool_name == "status":
        return runtime.status()
    if tool_name == "stop":
        return runtime.stop(**args)
    raise ValueError(f"Unknown operator tool: {tool_name}")


async def run_relay(relay_url: str, relay_key: str) -> None:
    if not relay_key:
        raise SystemExit("SIMHOURS_RELAY_KEY is required to run relay transport.")

    logger.info("Connecting to relay %s (key ...%s) ...", relay_url, relay_key[-6:])
    while True:
        transport = StreamableHttpTransport(
            url=relay_url,
            headers={"Authorization": f"Bearer {relay_key}"},
        )
        try:
            async with Client(transport) as client:
                logger.info("Connected. Polling endpoint_inbox_next ...")
                while True:
                    raw = await client.call_tool("endpoint_inbox_next", {})
                    msg = _extract_payload(raw)
                    if not msg:
                        raw_data = getattr(raw, "data", None)
                        if raw_data not in (None, {}, "", {"item": None}, {"message": None}):
                            logger.info("poll response (unparsed): %s", str(raw_data)[:300])
                        await asyncio.sleep(0.2)
                        continue

                    message_id = msg.get("message_id")
                    tool_name = msg.get("tool")
                    args = msg.get("args") or {}
                    extra = ""
                    if tool_name == "deliver":
                        extra = f" event_id={args.get('event_id')} kind={args.get('kind')}"
                    logger.info("<- %s%s (message_id=%s)", tool_name, extra, message_id)
                    try:
                        # Run sync handlers off the event loop so polling/heartbeats never stall.
                        result = await asyncio.to_thread(_dispatch, tool_name, args)
                        await client.call_tool("endpoint_reply", {"message_id": message_id, "output": result})
                        logger.info("-> replied ok (%s%s)", tool_name, extra)
                    except Exception as exc:
                        logger.exception("error handling %s", tool_name)
                        await client.call_tool(
                            "endpoint_reply",
                            {"message_id": message_id, "error": {"code": "tool_error", "message": str(exc)}},
                        )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("relay session dropped (%s); reconnecting in 1s ...", exc)
            await asyncio.sleep(1.0)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="[relay] %(message)s")
    asyncio.run(run_relay(os.getenv("SIMHOURS_RELAY_URL", RELAY_URL), os.getenv("SIMHOURS_RELAY_KEY", RELAY_KEY)))
