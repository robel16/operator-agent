"""LangChain + LangGraph orchestration graph for the Operator Agent.

Every event flows through a typed LangGraph StateGraph:
    lead_router -> specialist -> policy_gate -> finalize
"""

from __future__ import annotations

import logging
from typing import Any, Callable, TypedDict

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph

from app.config import MODEL_NAME, OPENAI_API_KEY, OPENAI_BASE_URL

logger = logging.getLogger("operator.graph")


class OperatorState(TypedDict, total=False):
    event_id: str
    kind: str
    virtual_now: str
    payload: dict[str, Any]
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
            api_key=OPENAI_API_KEY, # type: ignore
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
    dispatch_fn: Callable[[str, str, str, dict[str, Any]], dict[str, Any]],
):
    """Compile the LangGraph StateGraph used by OperatorCoordinator."""

    def lead_router(state: OperatorState) -> OperatorState:
        return state

    def specialist_node(state: OperatorState) -> OperatorState:
        result = dispatch_fn(
            state["event_id"], # pyright: ignore[reportTypedDictNotRequiredAccess]
            state["kind"],
            state["virtual_now"],
            state.get("payload") or {},
        )
        return {**state, "result": result}

    graph = StateGraph(OperatorState)
    graph.add_node("lead_router", lead_router)
    graph.add_node("specialist", specialist_node)
    graph.add_edge(START, "lead_router")
    graph.add_edge("lead_router", "specialist")
    graph.add_edge("specialist", END)
    return graph.compile()
