"""Hands-on LangGraph persistence demo matching Week 3 Session 1 slides.

Flow (every box is a node, saved to SQLite BEFORE the next node runs):

    draft --> policy_check --(act)---> send --> END
                           --(wait)--> approval (interrupt) --> policy_check
                           --(never)-> stop --> END

Try it in your terminal:
  # Hands-on 1: crash after draft, then resume in a NEW process
  CRASH=after_draft python operator_graph.py start acme
  python operator_graph.py resume acme

  # Hands-on 2: 15% discount pauses for owner approval, then refuse
  python operator_graph.py start initech 15
  python operator_graph.py refuse initech

  # Try opt-out (always blocked, even if approved)
  python operator_graph.py start umbrella 15 --optout
"""

from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path
from typing import Literal, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt


# 1. THE STATE (the shared form every node reads and updates)
class DealState(TypedDict, total=False):
    prospect_id: str
    discount_pct: int
    opted_out: bool
    draft: str
    tier: str
    approved: bool
    refused: bool
    sent: bool
    sent_key: str
    outcome: str


def _ensure_sent_table(db_path: Path) -> None:
    """Idempotency ledger: a fixed key makes a repeat send completely harmless."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sent_messages (
                idempotency_key TEXT PRIMARY KEY,
                prospect_id TEXT NOT NULL,
                body TEXT NOT NULL
            )
            """
        )
        conn.commit()


def _send_once(db_path: Path, key: str, prospect_id: str, body: str) -> bool:
    """Returns True if actually sent, False if this key was already sent before."""
    _ensure_sent_table(db_path)
    with sqlite3.connect(db_path) as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO sent_messages (idempotency_key, prospect_id, body) VALUES (?, ?, ?)",
            (key, prospect_id, body),
        )
        conn.commit()
        return cur.rowcount == 1


def build_graph(db_path: Path, *, crash_after_draft: bool = False):
    """Build and compile the persistent LangGraph flowchart backed by SqliteSaver."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    saver = SqliteSaver(conn)

    # NODE 1: Draft the message
    def draft_node(state: DealState) -> DealState:
        pid = os.getpid()
        discount = int(state.get("discount_pct", 0) or 0)
        text = f"Hi {state['prospect_id']}, our harness ships verified changes."
        if discount > 0:
            text += f" We can offer {discount}% off."
        print(f"[pid {pid}] draft: writing a NEW draft")
        if crash_after_draft:
            print(f"[pid {pid}] CRASH: killed after the draft")
            raise RuntimeError("Simulated crash after draft")
        return {"draft": text}

    # NODE 2: Code-enforced Policy Check (decides tier in Python, never prompt-only)
    def policy_check_node(state: DealState) -> DealState:
        pid = os.getpid()
        if state.get("opted_out"):
            tier = "never"
        elif state.get("discount_pct", 0) > 0 and not state.get("approved") and not state.get("refused"):
            tier = "wait"
        else:
            tier = "act"
        print(f"[pid {pid}] policy_check: tier = {tier}")
        return {"tier": tier}

    # NODE 3: Owner Approval (ALONE in its own node — avoids the "runs twice" trap!)
    def approval_node(state: DealState) -> DealState:
        pid = os.getpid()
        decision = interrupt(
            {
                "action": "Send reply with discount",
                "evidence": state.get("draft", ""),
                "tier": "wait_for_owner",
                "rule": "R-002: Discounts require owner approval",
                "on_yes": "Send the drafted reply with the discount",
                "on_no": "Send the reply WITHOUT the discount",
            }
        )
        print(f"[pid {pid}] approval: owner said {decision}")
        if str(decision).lower() in {"approve", "approved", "yes"}:
            return {"approved": True, "refused": False}
        # On refusal: strip discount from draft and mark refused so policy_check proceeds safely.
        clean_draft = f"Hi {state['prospect_id']}, our harness ships verified changes."
        return {"approved": False, "refused": True, "discount_pct": 0, "draft": clean_draft}

    # NODE 4: Send exactly once using a fixed idempotency key
    def send_node(state: DealState) -> DealState:
        pid = os.getpid()
        key = f"prospect:{state['prospect_id']}:send"
        newly_sent = _send_once(db_path, key, state["prospect_id"], state["draft"])
        if newly_sent:
            print(f"[pid {pid}] send: SENT: {state['draft']}")
            return {"sent": True, "sent_key": key, "outcome": "sent"}
        print(f"[pid {pid}] send: SKIPPED duplicate key={key}")
        return {"sent": True, "sent_key": key, "outcome": "deduped"}

    # NODE 5: Hard stop for "never" tier (e.g., opted-out prospect)
    def stop_node(state: DealState) -> DealState:
        pid = os.getpid()
        print(f"[pid {pid}] stop: BLOCKED (opted out — no approval can override)")
        return {"sent": False, "outcome": "blocked_opt_out"}

    def route_after_policy(state: DealState) -> Literal["send", "approval", "stop"]:
        if state["tier"] == "never":
            return "stop"
        if state["tier"] == "wait":
            return "approval"
        return "send"

    builder = StateGraph(DealState)
    builder.add_node("draft", draft_node)
    builder.add_node("policy_check", policy_check_node)
    builder.add_node("approval", approval_node)
    builder.add_node("send", send_node)
    builder.add_node("stop", stop_node)

    builder.add_edge(START, "draft")
    builder.add_edge("draft", "policy_check")
    builder.add_conditional_edges("policy_check", route_after_policy)
    builder.add_edge("approval", "policy_check")
    builder.add_edge("send", END)
    builder.add_edge("stop", END)

    return builder.compile(checkpointer=saver), conn


def thread_config(prospect_id: str) -> dict:
    """Deterministic thread_id so any restart can find the exact checkpoint."""
    return {"configurable": {"thread_id": f"prospect:{prospect_id}"}}


def main() -> None:
    if len(sys.argv) < 3:
        print(__doc__)
        raise SystemExit(1)

    cmd = sys.argv[1]
    prospect_id = sys.argv[2]
    db_path = Path(os.getenv("GRAPH_DB_PATH", "memory/operator_graph.db"))
    crash = os.getenv("CRASH", "") == "after_draft"
    graph, conn = build_graph(db_path, crash_after_draft=crash)
    config = thread_config(prospect_id)

    try:
        if cmd == "start":
            discount = int(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[3].isdigit() else 0
            opted_out = "--optout" in sys.argv
            try:
                out = graph.invoke(
                    {"prospect_id": prospect_id, "discount_pct": discount, "opted_out": opted_out},
                    config,
                    durability="sync",
                )
            except RuntimeError:
                raise SystemExit(1)
            if "__interrupt__" in out:
                info = out["__interrupt__"][0].value
                print(f"[pid {os.getpid()}] WAITING for the owner")
                print(f"    evidence: {info['evidence']}")
                print(f"    rule:     {info['rule']}")
                print(f"    on_no:    {info['on_no']}")
        elif cmd == "resume":
            graph.invoke(None, config, durability="sync")
        elif cmd in {"approve", "refuse"}:
            graph.invoke(Command(resume=cmd), config, durability="sync")
        else:
            print(f"Unknown command: {cmd}")
            raise SystemExit(1)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
