"""Outbound relay transport for running operator@1.0.0 behind NAT with no public URL."""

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

    logger.info("Connecting to relay %s ...", relay_url)
    transport = StreamableHttpTransport(
        url=relay_url,
        headers={"Authorization": f"Bearer {relay_key}"},
    )
    async with Client(transport) as client:
        logger.info("Connected. Polling endpoint_inbox_next ...")
        while True:
            try:
                raw = await client.call_tool("endpoint_inbox_next", {})
                msg = getattr(raw, "data", None)
                if not msg:
                    await asyncio.sleep(0.5)
                    continue
                if isinstance(msg, str):
                    msg = json.loads(msg)
                message_id = msg.get("message_id")
                tool_name = msg.get("tool")
                args = msg.get("args") or {}
                if not message_id or not tool_name:
                    continue

                logger.info("<- %s (message_id=%s)", tool_name, message_id)
                try:
                    result = _dispatch(tool_name, args)
                    await client.call_tool("endpoint_reply", {"message_id": message_id, "ok": True, "result": result})
                    logger.info("-> ok (%s)", tool_name)
                except Exception as exc:
                    logger.exception("error handling %s", tool_name)
                    await client.call_tool("endpoint_reply", {"message_id": message_id, "ok": False, "error": str(exc)})
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("relay poll error: %s", exc)
                await asyncio.sleep(2.0)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="[relay] %(message)s")
    asyncio.run(run_relay(os.getenv("SIMHOURS_RELAY_URL", RELAY_URL), os.getenv("SIMHOURS_RELAY_KEY", RELAY_KEY)))
