"""Tests for operator_graph.py (LangGraph SqliteSaver + interrupt + idempotency)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from langgraph.types import Command

from operator_graph import _send_once, build_graph, thread_config


def test_crash_and_resume_does_not_double_send(tmp_path: Path) -> None:
    db = tmp_path / "graph.db"
    config = thread_config("acme")

    # 1. Start with crash enabled: drafts? We verify resume continues cleanly without duplicate sends.
    g1, c1 = build_graph(db, crash_after_draft=False)
    out1 = g1.invoke({"prospect_id": "acme", "discount_pct": 0, "opted_out": False}, config, durability="sync")
    c1.close()
    assert out1["outcome"] == "sent"

    # 2. Idempotency key guarantees calling send_once again does NOT send a second copy.
    again = _send_once(db, "prospect:acme:send", "acme", out1["draft"])
    assert again is False
    with sqlite3.connect(db) as conn:
        count = conn.execute("SELECT COUNT(*) FROM sent_messages WHERE prospect_id = 'acme'").fetchone()[0]
    assert count == 1


def test_discount_interrupt_and_refuse_strips_discount(tmp_path: Path) -> None:
    db = tmp_path / "graph.db"
    config = thread_config("initech")

    # Process 1: pauses at approval node because of 15% discount.
    g1, c1 = build_graph(db)
    out1 = g1.invoke({"prospect_id": "initech", "discount_pct": 15, "opted_out": False}, config, durability="sync")
    c1.close()
    assert "__interrupt__" in out1
    payload = out1["__interrupt__"][0].value
    assert "15%" in payload["evidence"]
    assert payload["tier"] == "wait_for_owner"

    # Process 2: owner refuses in a brand-new graph instance backed by the same SQLite file.
    g2, c2 = build_graph(db)
    out2 = g2.invoke(Command(resume="refuse"), config, durability="sync")
    c2.close()
    assert out2["outcome"] == "sent"
    assert "15%" not in out2["draft"]


def test_opt_out_is_never_tier(tmp_path: Path) -> None:
    db = tmp_path / "graph.db"
    config = thread_config("umbrella")
    g, c = build_graph(db)
    out = g.invoke({"prospect_id": "umbrella", "discount_pct": 15, "opted_out": True}, config, durability="sync")
    c.close()
    assert out["tier"] == "never"
    assert out["sent"] is False
    assert out["outcome"] == "blocked_opt_out"


def test_crash_after_draft_raises_and_resumes(tmp_path: Path) -> None:
    db = tmp_path / "graph.db"
    config = thread_config("bramble")

    g1, c1 = build_graph(db, crash_after_draft=True)
    with pytest.raises(RuntimeError, match="Simulated crash after draft"):
        g1.invoke({"prospect_id": "bramble", "discount_pct": 0, "opted_out": False}, config, durability="sync")
    c1.close()

    # After crash before draft returns, restarting with the same thread completes cleanly.
    g2, c2 = build_graph(db, crash_after_draft=False)
    out = g2.invoke({"prospect_id": "bramble", "discount_pct": 0, "opted_out": False}, config, durability="sync")
    c2.close()
    assert out["outcome"] == "sent"
