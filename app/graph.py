"""LangChain + LangGraph orchestration graph for the Operator Agent.

Every event flows through a typed LangGraph StateGraph with 5 distinct specialist nodes
matching registries/agents.json:
    lead_router -> {lead_agent, research_agent, outreach_agent, conversation_agent, pilot_delivery_agent} -> policy_gate -> END
"""

from __future__ import annotations

import logging
from typing import Any, Callable, TypedDict

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph

from app.config import MODEL_NAME, OPENAI_API_KEY, OPENAI_BASE_URL

logger = logging.getLogger("operator.graph")

SPECIALIST_NODES = (
    "lead_agent",
    "research_agent",
    "outreach_agent",
    "conversation_agent",
    "pilot_delivery_agent",
)


class OperatorState(TypedDict, total=False):
    event_id: str
    kind: str
    virtual_now: str
    payload: dict[str, Any]
    active_agent: str
    result: dict[str, Any]


def llm_configured() -> bool:
    """True only when a plausibly real API key is configured (avoids 401 noise on placeholder keys)."""
    key = (OPENAI_API_KEY or "").strip()
    return len(key) >= 20 and not any(tok in key.lower() for tok in ("your-", "placeholder", "changeme", "example"))


def build_llm():
    """Return a LangChain ChatOpenAI client when a real key is configured, else None (deterministic mode)."""
    if not llm_configured():
        return None
    try:
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(
            model=MODEL_NAME,
            api_key=OPENAI_API_KEY,  # type: ignore
            base_url=OPENAI_BASE_URL,
            temperature=0,
            timeout=20,
            max_retries=1,
        )
    except Exception as exc:
        logger.warning("Could not initialize LangChain LLM (%s); using deterministic fallback.", exc)
        return None


def draft_reply_with_langchain(
    system_prompt: str,
    user_text: str,
    fallback: str,
    llm=None,
) -> str:
    """Draft a reply using LangChain messages with <untrusted_input> fencing, or return fallback."""
    if llm is None:
        return fallback
    try:
        msg = llm.invoke([SystemMessage(content=system_prompt), HumanMessage(content=user_text)])
        content = getattr(msg, "content", "")
        if isinstance(content, str) and content.strip():
            return content.strip()[:2000]
    except Exception as exc:
        logger.warning("LangChain invoke failed (%s); falling back to deterministic reply.", exc)
    return fallback


def build_operator_graph(
    handlers: dict[str, Callable[[str, str, str, dict[str, Any]], dict[str, Any]]],
    route_fn: Callable[[str, dict[str, Any]], str],
    gate_fn: Callable[[OperatorState], OperatorState] | None = None,
):
    """Compile the 5-specialist LangGraph StateGraph used by OperatorCoordinator."""

    def lead_router(state: OperatorState) -> OperatorState:
        target = route_fn(state["kind"], state.get("payload") or {})  # pyright: ignore[reportTypedDictNotRequiredAccess]
        if target not in handlers:
            target = "lead_agent"
        return {**state, "active_agent": target}

    def _select_specialist(state: OperatorState) -> str:
        return str(state.get("active_agent") or "lead_agent")

    def _make_specialist_node(agent_id: str) -> Callable[[OperatorState], OperatorState]:
        fn = handlers[agent_id]

        def _node(state: OperatorState) -> OperatorState:
            res = fn(
                state["event_id"],  # pyright: ignore[reportTypedDictNotRequiredAccess]
                state["kind"],
                state["virtual_now"],
                state.get("payload") or {},
            )
            return {**state, "active_agent": agent_id, "result": res}

        return _node

    def policy_gate_node(state: OperatorState) -> OperatorState:
        if gate_fn is not None:
            return gate_fn(state)
        return state

    graph = StateGraph(OperatorState)
    graph.add_node("lead_router", lead_router)
    for agent_id in SPECIALIST_NODES:
        graph.add_node(agent_id, _make_specialist_node(agent_id))
        graph.add_edge(agent_id, "policy_gate")
    graph.add_node("policy_gate", policy_gate_node)
    graph.add_conditional_edges(
        "lead_router",
        _select_specialist,
        {agent_id: agent_id for agent_id in SPECIALIST_NODES},
    )
    graph.add_edge(START, "lead_router")
    graph.add_edge("policy_gate", END)
    return graph.compile()
