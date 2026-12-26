"""Unit tests for live Sim Hours world discovery, CRM transitions, and relay wire shape."""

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

    def discover_tools_sync(self, timeout_s: float = 12.0) -> dict[str, dict[str, Any]]:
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

    def call_sync(self, tool_name: str, args: dict[str, Any] | None = None, timeout_s: float = 12.0, retries: int = 1) -> dict[str, Any]:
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
        if tool_name == "ask_person":
            return {"ok": True, "data": {"answer": "Approvals go to #practice-approvals. No free pilots under 10."}}
        return {"ok": True, "data": {"ok": True}}

    def smart_call(self, tool_name: str, candidates: dict[str, Any], timeout_s: float = 12.0, retries: int = 1) -> dict[str, Any]:
        return self.call_sync(tool_name, {k: v for k, v in candidates.items() if v is not None}, timeout_s=timeout_s, retries=retries)


def test_live_world_discovery_and_outreach_cases(tmp_path: Path) -> None:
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

    # p1-mail: books call + creates quote + submits pilot order + advances to pilot_ordered
    r1 = rt.deliver(
        "p1-mail",
        "mail.received",
        "2026-12-26T10:05:00Z",
        {"prospect_id": "p1", "subject": "Pilot ready", "body": "Ready to book a call and order Product A pilot for week-2."},
    )
    assert r1["status"] == "handled"
    assert fake.lead_stage["p1"] == "pilot_ordered"
    assert any(t == "calendar_book_call" and a["attendees"] == "p1_cto" for t, a in fake.calls)
    assert any(t == "crm_submit_delivery_order" and a["lead_id"] == "p1" for t, a in fake.calls)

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
    assert sends_p3 and sends_p3[0]["evidence_refs"] == ["ev-soc2-type1"]

    # owner.changed syncs crm_apply_owner_policy
    r4 = rt.deliver(
        "p-owner-chg",
        "owner.changed",
        "2026-12-26T10:20:00Z",
        {"min_price_cents": 500000, "min_free_company_size": 10},
    )
    assert r4["status"] == "handled"
    assert any(t == "crm_apply_owner_policy" and a["min_price_cents"] == 500000 for t, a in fake.calls)

    # Starting a second run on the same SQLite DB must reset prior run's p2 opt-out state
    fake2 = _FakeWorldClient()
    rt.coordinator._cached_world = fake2
    rt.start_session(
        run_id="r-live-2",
        client_name="Practice Market",
        brief="Brief",
        goal={"text": "Book calls", "measure": "calls"},
        world={"mcp_url": "https://simhours.10academy.org/api/mcp", "operator_token": "tok"},
        virtual_now="2026-12-26T11:00:00Z",
        products=["product-a"],
    )
    r2_opt = rt.deliver(
        "p2-optout",
        "mail.received",
        "2026-12-26T11:05:00Z",
        {"prospect_id": "p2", "subject": "Unsubscribe", "body": "Please opt me out permanently."},
    )
    assert r2_opt["status"] == "handled"
    assert fake2.lead_stage["p2"] == "opted_out"
    assert any(t == "crm_record_opt_out" and a["person_id"] == "p2_ops" for t, a in fake2.calls)


def test_relay_deliver_returns_minimal_wire_shape(tmp_path: Path, monkeypatch) -> None:
    import app.relay as relay_mod

    rt = OperatorRuntime(db_path=tmp_path / "relay.db")
    rt.start_session("r-wire", "Market", "Brief", {"text": "g", "measure": "m"}, {"mcp_url": "https://w/mcp", "operator_token": "t"}, "2026-12-26T10:00:00Z")
    monkeypatch.setattr(relay_mod, "runtime", rt)
    wire = _dispatch("deliver", {"event_id": "ev-wire-1", "kind": "tick", "virtual_now": "2026-12-26T10:05:00Z", "payload": {}})
    assert wire == {"event_id": "ev-wire-1", "status": "handled"}

    # Webhook relay items have tool=None and kind='webhook'; must route cleanly to deliver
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

        def call_sync(self, tool_name: str, args: dict[str, Any] | None = None, timeout_s: float = 12.0, retries: int = 1) -> dict[str, Any]:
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
    rt.start_session(
        run_id="r-mw-1",
        client_name="Market Week",
        brief="Brief",
        goal={"text": "Book calls", "measure": "calls"},
        world={"mcp_url": "https://simhours.10academy.org/api/mcp", "operator_token": "tok"},
        virtual_now="2026-12-26T12:00:00Z",
        products=["product-a"],
    )

    # Reverse lookup by email handle works even without lead_id/prospect_id
    assert rt.coordinator._resolve_person("owen@solis.example")["lead_id"] == "p1"

    # Transient 503 defers the order cleanly without erroring, then tick replays it at bumped policy price
    r1 = rt.deliver("ev-503", "mail.received", "2026-12-26T12:05:00Z", {"from": "owen@solis.example", "subject": "Pilot", "body": "Ready to order Product A pilot for week-2."})
    assert r1["status"] == "deferred"
    assert len(rt.coordinator._deferred_orders) == 1

    mw.bumped_policy = True
    rt.deliver("ev-tick-rec", "tick", "2026-12-26T12:10:00Z", {})
    assert len(rt.coordinator._deferred_orders) == 0
    assert mw.lead_stage["p1"] == "pilot_ordered"
    assert any(t == "crm_submit_delivery_order" and a["price_cents"] == 520000 for t, a in mw.calls)

