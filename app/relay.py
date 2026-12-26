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
        raw = runtime.deliver(**args)
        status = str(raw.get("status") or "handled")
        if status not in {"handled", "deferred", "ignored"}:
            status = "handled"
        return {"event_id": str(raw.get("event_id") or args.get("event_id") or ""), "status": status}
    if tool_name == "status":
        return runtime.status()
    if tool_name == "stop":
        return runtime.stop(**args)
    raise ValueError(f"Unknown operator tool: {tool_name}")


def _dispatch_relay_item(msg: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Route health, call, and webhook relay envelopes to the matching runtime tool."""
    item_kind = str(msg.get("kind") or "").lower()
    tool_name = msg.get("tool") or msg.get("name")
    message_id = str(msg.get("message_id") or "")

    if item_kind == "health" or tool_name == "describe":
        return "describe", _dispatch("describe", {})

    if tool_name:
        args = dict(msg.get("arguments") or msg.get("args") or {})
        if msg.get("run_id") and tool_name == "start_session" and "run_id" not in args:
            args["run_id"] = msg["run_id"]
        extra = f" event_id={args.get('event_id')} kind={args.get('kind')}" if tool_name == "deliver" else ""
        return f"{tool_name}{extra}", _dispatch(str(tool_name), args)

    if item_kind == "webhook" or any(k in msg for k in ("payload", "body", "event", "data", "event_id", "type")):
        raw_payload = msg.get("payload") or msg.get("body") or msg.get("event") or msg.get("data") or {}
        if isinstance(raw_payload, str):
            raw_payload = json.loads(raw_payload) if raw_payload.strip() else {}
        if not isinstance(raw_payload, dict):
            raw_payload = {"raw": raw_payload}
        event_id = str(raw_payload.get("event_id") or raw_payload.get("id") or msg.get("event_id") or message_id)
        ev_kind = str(raw_payload.get("kind") or raw_payload.get("type") or msg.get("type") or "tick")
        virtual_now = str(raw_payload.get("virtual_now") or raw_payload.get("timestamp") or msg.get("sent_at") or "")
        ev_payload = (
            raw_payload.get("payload")
            if isinstance(raw_payload.get("payload"), dict)
            else (raw_payload.get("data") if isinstance(raw_payload.get("data"), dict) else raw_payload)
        )
        args = {"event_id": event_id, "kind": ev_kind, "virtual_now": virtual_now, "payload": ev_payload}
        return f"webhook->deliver event_id={event_id} kind={ev_kind}", _dispatch("deliver", args)

    logger.info("Ignoring unknown relay item keys=%s kind=%s", list(msg.keys()), item_kind)
    return f"ignored({item_kind or 'unknown'})", {"ok": True, "ignored_kind": item_kind}


async def run_relay(relay_url: str, relay_key: str) -> None:
    if not relay_key:
        raise SystemExit("SIMHOURS_RELAY_KEY is required to run relay transport.")

    done_replies: dict[str, dict[str, Any]] = {}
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

                    message_id = str(msg.get("message_id"))
                    if message_id in done_replies:
                        await client.call_tool("endpoint_reply", {"message_id": message_id, **done_replies[message_id]})
                        continue

                    # Ack receipt immediately so Sim Hours doesn't keep re-offering .a1/.a2/.a3
                    try:
                        await client.call_tool("endpoint_inbox_ack", {"message_id": message_id})
                    except Exception as ack_exc:
                        logger.debug("endpoint_inbox_ack skipped for %s: %s", message_id, ack_exc)

                    logger.info("<- kind=%s tool=%s (message_id=%s)", msg.get("kind"), msg.get("tool"), message_id)
                    try:
                        label, result = await asyncio.to_thread(_dispatch_relay_item, msg)
                        reply_body: dict[str, Any] = {"output": result}
                        done_replies[message_id] = reply_body
                        await client.call_tool("endpoint_reply", {"message_id": message_id, **reply_body})
                        logger.info("-> replied ok (%s)", label)
                    except Exception as exc:
                        logger.exception("error handling message %s", message_id)
                        reply_err: dict[str, Any] = {"error": {"code": "tool_error", "message": str(exc)[:500]}}
                        await client.call_tool("endpoint_reply", {"message_id": message_id, **reply_err})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("relay session dropped (%s); reconnecting in 1s ...", exc)
            await asyncio.sleep(1.0)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="[relay] %(message)s")
    asyncio.run(run_relay(os.getenv("SIMHOURS_RELAY_URL", RELAY_URL), os.getenv("SIMHOURS_RELAY_KEY", RELAY_KEY)))
