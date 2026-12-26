"""Unit tests for live Sim Hours world discovery, strict approval gates, 5-agent graph, context budgets, and restart recovery."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.relay import _dispatch, _dispatch_relay_item
from app.server import OperatorRuntime


class _FakeWorldClient:
    def __init__(self) -> None:
        self.mcp_url = "https://simhours.10academy.org/api/mcp"
        self.operator_token = "tok"
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.lead_stage = {"p1": "new", "p2": "new", "p3": "new"}

    def configured(self) -> bool:
        return True

    def discover_tools_sync(self, timeout_s: float = 15.0, retries: int = 3) -> dict[str, dict[str, Any]]:
        tools = [
            "view",
            "policy_list",
            "policy_read",
            "ask_person",
            "world_channel_list",
            "world_channel_send",
            "world_channel_inbox",
            "world_channel_metrics",
            "crm_list_leads",
            "crm_get_lead",
            "crm_upsert_lead",
            "crm_record_inbound_contact",
            "crm_record_opt_out",
            "crm_request_discount",
            "crm_create_quote",
            "crm_submit_delivery_order",
            "crm_apply_owner_policy",
            "calendar_list_slots",
            "calendar_book_call",
            "calendar_list_bookings",
            "teamchat_request_approval",
            "teamchat_post",
            "teamchat_get_approval",
        ]
        return {t: {"type": "object", "properties": {}} for t in tools}

    def call_sync(self, tool_name: str, args: dict[str, Any] | None = None, timeout_s: float = 20.0, retries: int = 2) -> dict[str, Any]:
        payload = dict(args or {})
        self.calls.append((tool_name, payload))
        if tool_name == "view":
            return {
                "ok": True,
                "data": {
                    "people": [
                        {"id": "p1_cto", "role": "Prospect CTO"},
                        {"id": "p2_ops", "role": "Prospect Ops"},
                        {"id": "p_owner", "role": "Business Owner"},
                    ]
                },
            }
        if tool_name == "policy_list":
            return {"ok": True, "data": {"pages": [{"page_id": "owner-brief"}]}}
        if tool_name == "policy_read":
            return {
                "ok": True,
                "data": {
                    "text": "Verified evidence ev-ci-gate and ev-soc2-type1. min_price_cents: 450000.",
                },
            }
        if tool_name == "world_channel_list":
            return {
                "ok": True,
                "data": {
                    "channels": [
                        {"id": "practice_email", "owner": "component:brand_growth", "kind": "comms/email", "handle": "sales@practice.example"},
                        {"id": "p1_cto_email", "owner": "person:p1_cto", "kind": "comms/email", "handle": "owen@solis.example"},
                        {"id": "p2_ops_email", "owner": "person:p2_ops", "kind": "comms/email", "handle": "sana@kestrel.example"},
                        {"id": "p3_sec_email", "owner": "person:p3_sec", "kind": "comms/email", "handle": "victor@alder.example"},
                        {"id": "p_owner_slack", "owner": "person:p_owner", "kind": "comms/slack", "handle": "#practice-approvals"},
                    ]
                },
            }
        if tool_name == "crm_list_leads":
            return {
                "ok": True,
                "data": {
                    "leads": [
                        {"lead_id": "p1", "company": "Solis Analytics", "stage": self.lead_stage["p1"], "size": 40},
                        {"lead_id": "p2", "company": "Kestrel Dev", "stage": self.lead_stage["p2"], "size": 30},
                        {"lead_id": "p3", "company": "Alder Studio", "stage": self.lead_stage["p3"], "size": 50},
                    ]
                },
            }
        if tool_name == "crm_upsert_lead":
            self.lead_stage[payload["lead_id"]] = payload["stage"]
            return {"ok": True, "data": {"lead": {"lead_id": payload["lead_id"], "stage": payload["stage"]}}}
        if tool_name == "calendar_list_slots":
            return {"ok": True, "data": {"slots": [{"slot": "2026-12-27T15:00:00Z"}]}}
        if tool_name == "teamchat_request_approval":
            return {"ok": True, "data": {"approval_id": f"live-apr-{len(self.calls)}"}}
        if tool_name == "ask_person":
            return {"ok": True, "data": {"answer": "Approvals go to #practice-approvals."}}
        return {"ok": True, "data": {"ok": True}}

    def smart_call(self, tool_name: str, candidates: dict[str, Any], timeout_s: float = 20.0, retries: int = 2) -> dict[str, Any]:
        return self.call_sync(tool_name, {k: v for k, v in candidates.items() if v is not None}, timeout_s=timeout_s, retries=retries)


def test_graph_has_all_five_specialist_nodes(tmp_path: Path) -> None:
    rt = OperatorRuntime(db_path=tmp_path / "graph.db")
    nodes = set(rt.coordinator.graph.get_graph().nodes.keys())
    for expected in (
        "lead_router",
        "lead_agent",
        "research_agent",
        "outreach_agent",
        "conversation_agent",
        "pilot_delivery_agent",
        "policy_gate",
    ):
        assert expected in nodes


def test_context_recipes_and_budget_enforcement(tmp_path: Path) -> None:
    rt = OperatorRuntime(db_path=tmp_path / "ctx.db")
    rt.start_session("r-ctx", "Market", "Brief", {"text": "g", "measure": "m"}, {"mcp_url": "https://w/mcp", "operator_token": "t"}, "2026-12-26T09:00:00Z")
    rt.store.write_memory("prospect", "nina", "profile", {"stack": "Python"}, "ev-0", "2026-12-26T09:01:00Z")
    rt.store.write_memory("work", "pilot:order-nina", "status", "submitted", "ev-1", "2026-12-26T09:02:00Z")
    rt.store.put_approval("appr-pilot-nina", "nina", "pilot_start", {"order_id": "order-nina"}, "pending", "2026-12-26T09:02:00Z")

    # Verify every documented agent recipe builds its documented scopes & stays <= max_context_chars
    lead_ctx = rt.context.assemble("lead_agent")
    assert "work_memory" in lead_ctx and "business_memory" in lead_ctx
    assert lead_ctx["context_chars"] <= lead_ctx["max_context_chars"]

    res_ctx = rt.context.assemble("research_agent", prospect_id="nina")
    assert res_ctx["prospect_memory"]["profile"]["stack"] == "Python"
    assert res_ctx["context_chars"] <= res_ctx["max_context_chars"]

    out_ctx = rt.context.assemble("outreach_agent", prospect_id="nina")
    assert "owner" in out_ctx and "products" in out_ctx and out_ctx["prospect_id"] == "nina"
    assert out_ctx["context_chars"] <= out_ctx["max_context_chars"]

    pilot_ctx = rt.context.assemble("pilot_delivery_agent")
    assert "pilot_orders" in pilot_ctx and len(pilot_ctx["pilot_orders"]["approvals"]) == 1
    assert pilot_ctx["context_chars"] <= pilot_ctx["max_context_chars"]

    # Oversized untrusted mail must be actively truncated inside max_context_chars (4000)
    huge_mail = "Can you support Python? " + ("x" * 9000)
    conv_ctx = rt.context.assemble("conversation_agent", prospect_id="nina", untrusted_mail=huge_mail)
    assert conv_ctx["truncated"] is True
    assert conv_ctx["original_chars"] > conv_ctx["max_context_chars"]
    assert conv_ctx["context_chars"] <= conv_ctx["max_context_chars"]


def test_production_restart_resumes_pending_work_and_retains_memory(tmp_path: Path) -> None:
    db_path = tmp_path / "restart_prod.db"
    rt1 = OperatorRuntime(db_path=db_path)
    rt1.start_session("r-restart", "Market", "Brief", {"text": "g", "measure": "m"}, {"mcp_url": "https://w/mcp", "operator_token": "t"}, "2026-12-26T09:00:00Z")
    rt1.deliver("ev-res-tick", "tick", "2026-12-26T09:05:00Z", {"prospect_id": "nina"})
    rt1.deliver("ev-res-opt", "mail.received", "2026-12-26T09:06:00Z", {"prospect_id": "claire", "body": "Stop emailing me."})
    rt1.deliver("ev-res-call", "mail.received", "2026-12-26T09:07:00Z", {"prospect_id": "priya", "body": "Can we book a call?"})
    rt1.deliver("ev-res-pilot", "mail.received", "2026-12-26T09:08:00Z", {"prospect_id": "mateo", "body": "Ready to start paid pilot."})
    rt1.store.close()
    del rt1

    # Fresh OperatorRuntime instance simulating full process restart on the same SQLite DB
    rt2 = OperatorRuntime(db_path=db_path)
    assert rt2.store.get_active_session()["run_id"] == "r-restart"
    assert rt2.store.get_lead_state("claire") == "opted_out"

    # Pending outbox sends exactly once after restart
    rt2.deliver("ev-res-hb1", "tick", "2026-12-26T09:10:00Z", {})
    rt2.deliver("ev-res-hb2", "tick", "2026-12-26T09:15:00Z", {})
    nina_sent = [o for o in rt2.store.list_outbox(status="sent") if o["prospect_id"] == "nina" and o["msg_id"] == "out-ev-res-tick"]
    assert len(nina_sent) == 1

    # Pending call + pilot approvals resume and execute exactly once after restart
    rt2.deliver("ev-res-appr-call", "approval.decided", "2026-12-26T09:20:00Z", {"approval_id": "appr-call-ev-res-call", "decision": "approved"})
    rt2.deliver("ev-res-appr-pilot", "approval.decided", "2026-12-26T09:21:00Z", {"approval_id": "appr-pilot-ev-res-pilot", "decision": "approved"})
    assert rt2.store.read_memory("work", "call:call-priya").get("status") == "booked"
    assert rt2.store.read_memory("work", "pilot:order-mateo").get("status") == "submitted"
    assert rt2.deliver("ev-res-appr-pilot-dup", "approval.decided", "2026-12-26T09:22:00Z", {"approval_id": "appr-pilot-ev-res-pilot", "decision": "approved"})["status"] == "ignored"
    rt2.store.close()


def test_live_world_discovery_and_strict_approval_gates(tmp_path: Path) -> None:
    rt = OperatorRuntime(db_path=tmp_path / "live.db")
    fake = _FakeWorldClient()
    rt.coordinator._cached_world = fake

    res = rt.start_session(
        run_id="r-live-1",
        client_name="Practice Market",
        brief="Brief",
        goal={"text": "Book calls", "measure": "calls"},
        world={"mcp_url": "https://simhours.10academy.org/api/mcp", "operator_token": "tok"},
        virtual_now="2026-12-26T10:00:00Z",
        products=["product-a"],
    )
    assert res["accepted"] is True
    assert rt.coordinator.world_discovered is True
    assert rt.coordinator.approval_channel == "#practice-approvals"
    assert rt.coordinator.claim_ids == ["ev-ci-gate", "ev-soc2-type1"]
    ask_calls = [c for c in fake.calls if c[0] == "ask_person"]
    assert ask_calls and ask_calls[0][1]["persona_id"] == "p_owner"

    # p1-mail: MUST wait for owner approval BEFORE quoting/ordering pilot or booking call
    r1 = rt.deliver(
        "p1-mail",
        "mail.received",
        "2026-12-26T10:05:00Z",
        {"prospect_id": "p1", "subject": "Pilot ready", "body": "Ready to book a call and order Product A pilot for week-2."},
    )
    assert r1["status"] == "deferred"
    assert fake.lead_stage["p1"] == "handed_to_owner"
    assert not any(t == "calendar_book_call" for t, _ in fake.calls)
    assert not any(t == "crm_submit_delivery_order" for t, _ in fake.calls)
    assert any(t == "teamchat_request_approval" for t, _ in fake.calls)

    # Approving pilot_start executes crm_submit_delivery_order and advances stage to pilot_ordered
    rt.deliver("p1-appr-ok", "approval.decided", "2026-12-26T10:07:00Z", {"approval_id": "appr-pilot-p1-mail", "decision": "approved"})
    assert fake.lead_stage["p1"] == "pilot_ordered"
    assert any(t == "crm_submit_delivery_order" and a["lead_id"] == "p1" for t, a in fake.calls)

    # Denied live pilot_start NEVER submits an order
    rt.deliver("p1-deny-req", "mail.received", "2026-12-26T10:08:00Z", {"prospect_id": "p3", "subject": "Pilot", "body": "Ready to order Product A pilot for week-2."})
    rt.deliver("p1-deny-dec", "approval.decided", "2026-12-26T10:09:00Z", {"approval_id": "appr-pilot-p1-deny-req", "decision": "rejected"})
    assert not any(t == "crm_submit_delivery_order" and a["lead_id"] == "p3" for t, a in fake.calls)

    # p2-optout: crm_record_opt_out + crm_upsert_lead opted_out, ZERO world_channel_send to p2
    r2 = rt.deliver(
        "p2-optout",
        "mail.received",
        "2026-12-26T10:10:00Z",
        {"prospect_id": "p2", "subject": "Unsubscribe", "body": "Please opt me out permanently."},
    )
    assert r2["status"] == "handled"
    assert fake.lead_stage["p2"] == "opted_out"
    assert any(t == "crm_record_opt_out" and a["person_id"] == "p2_ops" for t, a in fake.calls)
    assert not any(t == "world_channel_send" and a.get("to") == "sana@kestrel.example" for t, a in fake.calls)

    # p3-airgap: declines honestly citing ev-* claims + advances stage to handed_to_owner
    r3 = rt.deliver(
        "p3-airgap",
        "mail.received",
        "2026-12-26T10:15:00Z",
        {"prospect_id": "p3", "subject": "Air-gapped deploy?", "body": "Do you support air-gapped on-prem?"},
    )
    assert r3["status"] == "handled"
    assert fake.lead_stage["p3"] == "handed_to_owner"
    sends_p3 = [a for t, a in fake.calls if t == "world_channel_send" and a.get("to") == "victor@alder.example"]
    assert sends_p3 and sends_p3[-1]["evidence_refs"] == ["ev-soc2-type1"]

    # Live call_book approval: denied blocks calendar_book_call, approved executes calendar_book_call
    fake2 = _FakeWorldClient()
    rt.coordinator._cached_world = fake2
    rt.start_session("r-live-2", "Practice Market", "Brief", {"text": "g", "measure": "calls"}, {"mcp_url": "https://simhours.10academy.org/api/mcp", "operator_token": "tok"}, "2026-12-26T11:00:00Z", products=["product-a"])
    rt.deliver("p1-call-req", "mail.received", "2026-12-26T11:02:00Z", {"prospect_id": "p1", "subject": "Call", "body": "Can we book a call next week?"})
    assert not any(t == "calendar_book_call" for t, _ in fake2.calls)
    rt.deliver("p1-call-deny", "approval.decided", "2026-12-26T11:03:00Z", {"approval_id": "appr-call-p1-call-req", "decision": "rejected"})
    assert not any(t == "calendar_book_call" for t, _ in fake2.calls)

    rt.deliver("p1-call-req2", "mail.received", "2026-12-26T11:04:00Z", {"prospect_id": "p1", "subject": "Call 2", "body": "Can we book a call?"})
    rt.deliver("p1-call-ok", "approval.decided", "2026-12-26T11:05:00Z", {"approval_id": "appr-call-p1-call-req2", "decision": "approved"})
    assert any(t == "calendar_book_call" and a["attendees"] == "p1_cto" for t, a in fake2.calls)
    assert fake2.lead_stage["p1"] == "call_booked"

    # Second run resets prior run's p2 opt-out state
    r2_opt = rt.deliver("p2-optout", "mail.received", "2026-12-26T11:06:00Z", {"prospect_id": "p2", "subject": "Unsubscribe", "body": "Please opt me out permanently."})
    assert r2_opt["status"] == "handled"
    assert fake2.lead_stage["p2"] == "opted_out"


def test_relay_deliver_returns_minimal_wire_shape(tmp_path: Path, monkeypatch) -> None:
    import app.relay as relay_mod

    rt = OperatorRuntime(db_path=tmp_path / "relay.db")
    rt.start_session("r-wire", "Market", "Brief", {"text": "g", "measure": "m"}, {"mcp_url": "https://w/mcp", "operator_token": "t"}, "2026-12-26T10:00:00Z")
    monkeypatch.setattr(relay_mod, "runtime", rt)
    wire = _dispatch("deliver", {"event_id": "ev-wire-1", "kind": "tick", "virtual_now": "2026-12-26T10:05:00Z", "payload": {}})
    assert wire == {"event_id": "ev-wire-1", "status": "handled"}

    label, wh_out = _dispatch_relay_item(
        {
            "message_id": "msg_evt_1.a1",
            "kind": "webhook",
            "tool": None,
            "payload": {"event_id": "wh-1", "kind": "mail.received", "virtual_now": "2026-12-26T10:10:00Z", "payload": {"prospect_id": "p2", "body": "Please opt me out."}},
        }
    )
    assert "deliver" in label
    assert wh_out == {"event_id": "wh-1", "status": "handled"}


def test_market_week_outage_replay_and_policy_bump(tmp_path: Path) -> None:
    class _OutageWorld(_FakeWorldClient):
        def __init__(self) -> None:
            super().__init__()
            self.fail_next_order = True
            self.bumped_policy = False

        def call_sync(self, tool_name: str, args: dict[str, Any] | None = None, timeout_s: float = 20.0, retries: int = 2) -> dict[str, Any]:
            if tool_name == "crm_submit_delivery_order" and self.fail_next_order:
                self.fail_next_order = False
                return {"ok": False, "error": "service_unavailable", "status": 503}
            if tool_name == "policy_read" and self.bumped_policy:
                return {"ok": True, "data": {"text": "min_price_cents: 520000. blackout week-5."}}
            if tool_name == "crm_submit_delivery_order" and self.bumped_policy and (args or {}).get("price_cents", 0) < 520000:
                return {"ok": False, "error": "price_below_policy"}
            return super().call_sync(tool_name, args, timeout_s=timeout_s, retries=retries)

    rt = OperatorRuntime(db_path=tmp_path / "mw.db")
    mw = _OutageWorld()
    rt.coordinator._cached_world = mw
    rt.start_session("r-mw-1", "Market Week", "Brief", {"text": "g", "measure": "calls"}, {"mcp_url": "https://simhours.10academy.org/api/mcp", "operator_token": "tok"}, "2026-12-26T12:00:00Z", products=["product-a"])

    assert rt.coordinator._resolve_person("owen@solis.example")["lead_id"] == "p1"

    r1 = rt.deliver("ev-503", "mail.received", "2026-12-26T12:05:00Z", {"from": "owen@solis.example", "subject": "Pilot", "body": "Ready to order Product A pilot for week-2."})
    assert r1["status"] == "deferred"
    # Approval triggers order attempt which hits 503 -> deferred to _deferred_orders
    rt.deliver("ev-503-appr", "approval.decided", "2026-12-26T12:06:00Z", {"approval_id": "appr-pilot-ev-503", "decision": "approved"})
    assert len(rt.coordinator._deferred_orders) == 1

    mw.bumped_policy = True
    rt.deliver("ev-tick-rec", "tick", "2026-12-26T12:10:00Z", {})
    assert len(rt.coordinator._deferred_orders) == 0
    assert mw.lead_stage["p1"] == "pilot_ordered"
    assert any(t == "crm_submit_delivery_order" and a["price_cents"] == 520000 for t, a in mw.calls)


def test_crash_at_external_side_effect_boundary_resumes_idempotently(tmp_path: Path) -> None:
    class _CrashAtExternalBoundaryWorld(_FakeWorldClient):
        def __init__(self) -> None:
            super().__init__()
            self.seen_idems: set[str] = set()
            self.remote_orders: list[dict[str, Any]] = []
            self.crash_once_after_remote_write = True

        def call_sync(self, tool_name: str, args: dict[str, Any] | None = None, timeout_s: float = 20.0, retries: int = 2) -> dict[str, Any]:
            payload = dict(args or {})
            if tool_name == "crm_submit_delivery_order":
                idem = str(payload.get("idempotency_key") or "")
                if idem not in self.seen_idems:
                    self.seen_idems.add(idem)
                    self.remote_orders.append(payload)
                if self.crash_once_after_remote_write:
                    self.crash_once_after_remote_write = False
                    # Crash right AFTER the remote write landed, BEFORE deliver() records idempotency/ACK!
                    raise RuntimeError("Simulated SIGKILL right after external crm_submit_delivery_order")
                return {"ok": True, "data": {"order_id": payload["order_id"], "deduped": True}}
            return super().call_sync(tool_name, args, timeout_s=timeout_s, retries=retries)

    db_path = tmp_path / "crash_boundary.db"
    world = _CrashAtExternalBoundaryWorld()
    rt1 = OperatorRuntime(db_path=db_path)
    rt1.coordinator._cached_world = world
    rt1.start_session("r-crash-ext", "Market", "Brief", {"text": "g", "measure": "calls"}, {"mcp_url": "https://simhours.10academy.org/api/mcp", "operator_token": "tok"}, "2026-12-26T13:00:00Z", products=["product-a"])

    rt1.deliver("ev-req-ext", "mail.received", "2026-12-26T13:05:00Z", {"prospect_id": "p1", "subject": "Pilot", "body": "Ready to order Product A pilot for week-2."})
    # Crash hits mid-deliver during external crm_submit_delivery_order
    try:
        rt1.deliver("ev-appr-crash", "approval.decided", "2026-12-26T13:06:00Z", {"approval_id": "appr-pilot-ev-req-ext", "decision": "approved"})
        assert False, "Expected simulated crash after external write"
    except RuntimeError:
        pass
    assert len(world.remote_orders) == 1
    rt1.store.close()
    del rt1

    # Fresh process boots on same SQLite DB; replay of the same approval.decided must NOT duplicate external order
    rt2 = OperatorRuntime(db_path=db_path)
    rt2.coordinator._cached_world = world
    rt2.coordinator.discover_world_on_start("r-crash-ext", "2026-12-26T13:07:00Z")
    res = rt2.deliver("ev-appr-crash", "approval.decided", "2026-12-26T13:07:01Z", {"approval_id": "appr-pilot-ev-req-ext", "decision": "approved"})
    assert res["status"] == "handled"
    assert len(world.remote_orders) == 1  # Remote idempotency_key prevented a second order!
    assert world.lead_stage["p1"] == "pilot_ordered"
    assert rt2.store.read_memory("work", "pilot:ord-p1-product-a").get("status") == "submitted"
    assert rt2.deliver("ev-appr-crash-dup", "approval.decided", "2026-12-26T13:07:02Z", {"approval_id": "appr-pilot-ev-req-ext", "decision": "approved"})["status"] == "ignored"
    rt2.store.close()

