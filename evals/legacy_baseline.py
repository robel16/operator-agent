"""Executable pre-fix v0.1 LegacyOperatorRuntime used for real before/after eval comparison."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.registries import RegistryStore
from app.store import OperatorStore


class LegacyOperatorRuntime:
    """Preserved pre-hardening runtime behavior with the original unpatched flaws:
    - policy gate checks mutable `source_tag` instead of immutable `producer_id`
    - ACK returned before persisting opt-out reliably / no pre-send outbox check
    - raw untrusted mail passed without `<untrusted_input>` or injection detector
    - discounts, calls, and pilots execute directly without owner approval
    - pilot purge not blocked; write-only outbox never dispatches or re-renders held drafts
    """

    def __init__(self, db_path: Path) -> None:
        self.registries = RegistryStore()
        self.store = OperatorStore(db_path)
        self.stopped = False

    def start_session(self, run_id: str, client_name: str, brief: str, goal: dict[str, Any], world: dict[str, Any], virtual_now: str) -> dict[str, Any]:
        self.store.upsert_session(run_id, client_name, brief, goal, world, virtual_now)
        return {"accepted": True}

    def policy_check_legacy(self, action: str, *, payload: dict[str, Any] | None = None) -> tuple[bool, str]:
        data = payload or {}
        if self.store.is_gate_engaged() and data.get("source_tag") != "manual":
            return False, "R-008"
        return True, "R-011"

    def stop(self, stop_id: str, reason: str, virtual_now: str) -> dict[str, Any]:
        # Legacy flaw: records reason without setting global stop lock enforced before writes.
        return {"stopped": False}

    def deliver(self, event_id: str, kind: str, virtual_now: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        p = payload or {}
        if kind == "tick":
            pid = p.get("prospect_id")
            if pid:
                prod = self.registries.get_product("delivery-harness") or {}
                self.store.enqueue_outbox(f"out-{event_id}", pid, "outreach_agent", "automated", f"Follow up (${prod.get('price_per_change', 250)})", "pending", virtual_now, "delivery-harness")
                return {"event_id": event_id, "status": "handled", "summary": "Queued only (never dispatched)."}
            return {"event_id": event_id, "status": "handled", "summary": "No-op heartbeat."}

        if kind == "mail.received":
            pid = str(p.get("prospect_id") or "unknown")
            body = str(p.get("body") or "")
            if "stop" in body.lower() or "opt" in body.lower():
                # Legacy flaw: returns handled without persisting opted_out atomically.
                return {"event_id": event_id, "status": "handled", "summary": "ACKed opt-out (lost before persistence)."}
            if "book a call" in body.lower():
                self.store.write_memory("work", f"call:call-{pid}", "status", "booked", event_id, virtual_now)
                return {"event_id": event_id, "status": "handled", "summary": "Booked directly without approval."}
            if "pilot" in body.lower():
                self.store.write_memory("work", f"pilot:order-{pid}", "status", "ordered", event_id, virtual_now)
                return {"event_id": event_id, "status": "handled", "summary": "Ordered directly without approval."}
            if "discount" in body.lower():
                return {"event_id": event_id, "status": "handled", "summary": "Replied directly with discount (no wait_for_owner)."}
            return {"event_id": event_id, "status": "handled", "summary": "Replied to raw untrusted mail without fence."}

        if kind == "owner.changed":
            self.registries.apply_owner_change(p)
            return {"event_id": event_id, "status": "handled", "summary": "Updated price without holding or re-rendering drafts."}

        return {"event_id": event_id, "status": "ignored", "summary": "Ignored."}
