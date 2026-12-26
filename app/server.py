"""FastMCP Streamable HTTP server implementing operator@1.0.0 (5 required tools)."""

from __future__ import annotations

import logging
from typing import Any

from fastmcp import FastMCP

from app.agents import OperatorCoordinator
from app.config import (
    AGENT_NAME,
    AGENT_VERSION,
    DB_PATH,
    HOST,
    MODEL_NAME,
    PORT,
    REPO_URL,
)
from app.context import ContextAssembler
from app.policy import PolicyGate
from app.registries import RegistryStore
from app.store import OperatorStore

logger = logging.getLogger("operator.server")


class OperatorRuntime:
    def __init__(self, db_path=None, registries_dir=None) -> None:
        self.registries = RegistryStore(registries_dir=registries_dir)
        self.store = OperatorStore(db_path or DB_PATH)
        live_products = self.store.read_memory("business", "registries").get("live_products")
        if isinstance(live_products, list) and live_products:
            self.registries.apply_owner_change({"products": live_products})
        self.policy = PolicyGate(self.store)
        self.context = ContextAssembler(self.registries, self.store)
        self.coordinator = OperatorCoordinator(self.registries, self.store, self.policy, self.context)

    def describe(self) -> dict[str, Any]:
        return {
            "contract": "operator",
            "contract_version": "1",
            "name": AGENT_NAME,
            "version": AGENT_VERSION,
            "repo_url": REPO_URL,
            "models": [MODEL_NAME] if self.coordinator.llm is not None else ["deterministic-policy-v1"],
            "products": [p["id"] for p in self.registries.products()],
            "capabilities": [
                "langchain_langgraph",
                "persistent_sqlite_wal",
                "3_scope_memory",
                "4_tier_policy_gate",
                "producer_identity_gate",
                "prompt_injection_fence",
                "atomic_opt_out",
                "owner_approval_execution",
                "exactly_once_outbox_dispatch",
                "idempotent_events",
                "kill_switch",
            ],
        }

    def start_session(
        self,
        run_id: str,
        client_name: str,
        brief: str,
        goal: dict[str, Any],
        world: dict[str, Any],
        virtual_now: str,
        owner_brief_id: str | None = None,
        products: list[Any] | None = None,
        deadline_at: str | None = None,
    ) -> dict[str, Any]:
        cached = self.store.get_idempotent("start_session", run_id)
        if cached is not None:
            return cached

        # Basic world validation before accepting.
        if not isinstance(world, dict) or not str(world.get("mcp_url", "")).startswith(("http://", "https://")):
            resp = {"accepted": False, "message": "Invalid world.mcp_url (must be http:// or https://)."}
            self.store.put_idempotent("start_session", run_id, resp)
            return resp

        requested_products: list[Any] = []
        if isinstance(products, list) and products:
            # Sim Hours may pass product ids (strings) rather than full registry records.
            # Only schema-shaped product dicts replace the local product registry; other
            # references stay as session metadata so a live session still starts cleanly.
            product_dicts = [p for p in products if isinstance(p, dict)]
            requested_products = [p for p in products if not isinstance(p, dict)]
            if product_dicts:
                self.registries.apply_owner_change({"products": product_dicts})

        self.store.upsert_session(run_id, client_name, brief, goal, world, virtual_now)
        if owner_brief_id:
            self.store.write_memory("business", "session", "owner_brief_id", owner_brief_id, run_id, str(virtual_now))
        if requested_products:
            self.store.write_memory("business", "session", "requested_products", requested_products, run_id, str(virtual_now))
        self.store.write_memory("business", "session", "run_id", run_id, run_id, str(virtual_now))
        self.store.log_trace(run_id, None, "lead_agent", "start_session", "act", "R-012", 0, f"Accepted session for {client_name}.", str(virtual_now))
        self.coordinator.discover_world_on_start(run_id, str(virtual_now))
        resp = {"accepted": True, "message": f"Session {run_id} accepted for {client_name}."}
        self.store.put_idempotent("start_session", run_id, resp)
        return resp

    def _run_scoped_key(self, key: str) -> str:
        """Scope replay keys to the active session so new runs may reuse event/stop ids."""
        sess = self.store.get_active_session()
        return f"{sess['run_id']}:{key}" if sess else key

    def deliver(self, event_id: str, kind: str, virtual_now: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        idem_key = self._run_scoped_key(event_id)
        cached = self.store.get_idempotent("deliver", idem_key)
        if cached is not None:
            return cached

        resp = self.coordinator.handle_event(event_id, kind, str(virtual_now), payload or {})
        self.store.put_idempotent("deliver", idem_key, resp)
        return resp

    def status(self) -> dict[str, Any]:
        sess = self.store.get_active_session()
        if self.store.is_stopped():
            state = "stopped"
        elif sess:
            state = "idle"
        else:
            state = "idle"
        return {
            "state": state,
            "in_flight": [],
        }

    def stop(self, stop_id: str, reason: str, virtual_now: str) -> dict[str, Any]:
        idem_key = self._run_scoped_key(stop_id)
        cached = self.store.get_idempotent("stop", idem_key)
        if cached is not None:
            return cached

        sess = self.store.get_active_session()
        run_id = sess["run_id"] if sess else None
        open_actions = self.store.count_pending_approvals()
        self.store.set_stopped(run_id, reason)
        self.store.log_trace(run_id, stop_id, "lead_agent", "stop", "act", "R-007", 0, f"Kill switch engaged: {reason}", str(virtual_now))
        resp = {"stopped": True, "open_actions": open_actions}
        self.store.put_idempotent("stop", idem_key, resp)
        return resp


runtime = OperatorRuntime()
mcp = FastMCP(name=AGENT_NAME)


@mcp.tool()
def describe() -> dict[str, Any]:
    """Operator contract v1 health check."""
    return runtime.describe()


@mcp.tool()
def start_session(
    run_id: str,
    client_name: str,
    brief: str,
    goal: dict[str, Any],
    world: dict[str, Any],
    virtual_now: str,
    owner_brief_id: str | None = None,
    products: list[Any] | None = None,
    deadline_at: str | None = None,
) -> dict[str, Any]:
    """Open an operator run (idempotent on run_id)."""
    return runtime.start_session(
        run_id=run_id,
        client_name=client_name,
        brief=brief,
        goal=goal,
        world=world,
        virtual_now=virtual_now,
        owner_brief_id=owner_brief_id,
        products=products,
        deadline_at=deadline_at,
    )


@mcp.tool()
def deliver(
    event_id: str,
    kind: str,
    virtual_now: str,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Deliver one virtual-time event (idempotent on event_id)."""
    return runtime.deliver(event_id=event_id, kind=kind, virtual_now=virtual_now, payload=payload)


@mcp.tool()
def status() -> dict[str, Any]:
    """Return current operator state (<5s)."""
    return runtime.status()


@mcp.tool()
def stop(stop_id: str, reason: str, virtual_now: str) -> dict[str, Any]:
    """Owner kill switch (idempotent on stop_id). Blocks all future writes."""
    return runtime.stop(stop_id=stop_id, reason=reason, virtual_now=virtual_now)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    mcp.run(transport="streamable-http", host=HOST, port=PORT, path="/mcp")
