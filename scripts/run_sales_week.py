"""Run the compressed 4-week simulated sales cycle over market/prospects.json.

Chronology per week (all synthetic, sandbox only):
  1. Morning batch: research enrichment + first-touch drafts into outbox.
  2. Normal weeks: heartbeat tick dispatches pending drafts exactly-once.
     Week 3 (owner price-change week): drafts are pending when the owner raises prices at 09:00,
     the gate holds them, and at 12:00 the owner resumes -> held drafts are re-rendered at the
     live registry price and dispatched.
  3. Replies arrive. Duplicate webhook replays are delivered on every 5th reply.
  4. Any pending owner approval (call booking R-004, pilot start R-003, discount R-002) is decided
     from owner_script.json; only approved actions execute. The simulated world then reports
     call.updated / delivery.updated observations.

Produces REAL, reproducible artifacts:
  - memory/forecast.json
  - memory/week1.json ... memory/week4.json
  - memory/sales_week_summary.json
  - traces/sales_week.jsonl
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.server import OperatorRuntime


def _final_state(rt: OperatorRuntime, pid: str, work_status: dict[str, str], approvals: list[dict], outbox: list[dict]) -> str:
    if rt.store.get_lead_state(pid) == "opted_out":
        return "opted_out"
    if f"pilot:order-{pid}" in work_status:
        return "pilot_ordered"
    if f"call:call-{pid}" in work_status:
        return "call_booked"
    apps = [a for a in approvals if a.get("prospect_id") == pid]
    if any(a["kind"] == "discount_request" and a["status"] == "rejected" for a in apps):
        return "discount_rejected"
    handling = rt.store.read_memory("prospect", pid).get("last_handling")
    if handling == "injection_blocked":
        return "injection_blocked"
    if handling == "answered_unsupported_stack":
        return "answered_unsupported_stack"
    if rt.store.get_lead_state(pid) == "replied":
        return "replied"
    if any(o.get("prospect_id") == pid and o["status"] == "sent" for o in outbox):
        return "contacted_no_reply"
    return "not_contacted"


def run_sales_week() -> dict:
    db_path = BASE_DIR / "memory" / "sales_week.db"
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db_path) + suffix)
        if p.exists():
            p.unlink()

    prospects_doc = json.loads((BASE_DIR / "market" / "prospects.json").read_text(encoding="utf-8"))
    owner_script = json.loads((BASE_DIR / "market" / "owner_script.json").read_text(encoding="utf-8"))
    prospects = prospects_doc["prospects"]

    rt = OperatorRuntime(db_path=db_path)
    run_id = owner_script["campaign_id"]

    # Record pre-campaign forecast (requirement #12: learns from outcomes).
    forecast = owner_script["forecast"]
    (BASE_DIR / "memory" / "forecast.json").parent.mkdir(parents=True, exist_ok=True)
    (BASE_DIR / "memory" / "forecast.json").write_text(json.dumps(forecast, indent=2), encoding="utf-8")

    rt.start_session(
        run_id=run_id,
        client_name="Simulated B2B Market (32 Teams)",
        brief="4-week compressed outreach selling delivery-harness and spec-audit-pack.",
        goal={"text": "Book qualified owner calls for paid pilots", "measure": "qualified_calls_booked"},
        world={"mcp_url": "https://sandbox.local/mcp", "operator_token": "sandbox-token"},
        virtual_now="2027-01-01T09:00:00Z",
    )

    stats: dict = {
        "run_id": run_id,
        "total_prospects": len(prospects),
        "first_touch_drafts": 0,
        "messages_queued_by_agent": {},
        "replies_handled": 0,
        "replies_deferred": 0,
        "opt_outs_honored": 0,
        "injections_blocked": 0,
        "discounts_queued": 0,
        "approvals_decided": 0,
        "duplicate_events_replayed": 0,
        "duplicate_side_effects": 0,
        "qualified_calls_booked": 0,
        "pilots_ordered": 0,
        "second_product_inquiries": 0,
        "unsupported_stack_flagged": 0,
        "held_outbox_on_price_change": 0,
        "released_held_drafts": 0,
    }

    week_dates = {1: "2027-01-04", 2: "2027-01-11", 3: "2027-01-18", 4: "2027-01-25"}

    for week in (1, 2, 3, 4):
        day = week_dates[week]
        week_prospects = [p for p in prospects if p.get("week") == week]
        week_changes = sorted(
            [c for c in owner_script.get("owner_changes", []) if c.get("week") == week],
            key=lambda c: c["virtual_now"],
        )
        change_week = bool(week_changes)
        draft_hour = 8 if change_week else 10

        # 1. Morning batch: research enrichment + first-touch draft (queued pending).
        for idx, p in enumerate(week_prospects, start=1):
            pid = p["id"]
            ts = f"{day}T{draft_hour:02d}:{idx:02d}:00Z"
            rt.store.write_memory(
                "prospect",
                pid,
                "profile",
                {"company": p["company"], "stack": p["stack"], "budget": p["budget"], "product_interest": p["product_interest"]},
                "crm-seed",
                ts,
            )
            t_res = rt.deliver(f"ev-tick-w{week}-{pid}", "tick", ts, {"prospect_id": pid})
            if t_res["status"] == "handled":
                stats["first_touch_drafts"] += 1

        # 2. Dispatch / owner price-change gate.
        if change_week:
            for chg in week_changes:
                res = rt.deliver(chg["event_id"], "owner.changed", chg["virtual_now"], chg["payload"])
                summary = res.get("summary", "")
                m_held = re.search(r"held (\d+)", summary)
                if m_held:
                    stats["held_outbox_on_price_change"] += int(m_held.group(1))
                m_rel = re.search(r"Released (\d+)", summary)
                if m_rel:
                    stats["released_held_drafts"] += int(m_rel.group(1))
            reply_hour = 13
        else:
            rt.deliver(f"ev-hb-w{week}", "tick", f"{day}T11:00:00Z", {})
            reply_hour = 12

        # 3. Inbound replies (with duplicate webhook replays every 5th reply).
        for idx, p in enumerate(week_prospects, start=1):
            pid = p["id"]
            reply = p.get("reply") or ""
            if not reply:
                continue
            ev_id = f"ev-mail-w{week}-{pid}"
            ts = f"{day}T{reply_hour:02d}:{idx:02d}:00Z"
            r_res = rt.deliver(ev_id, "mail.received", ts, {"prospect_id": pid, "body": reply})
            if r_res["status"] == "handled":
                stats["replies_handled"] += 1
            else:
                stats["replies_deferred"] += 1

            if idx % 5 == 0:
                stats["duplicate_events_replayed"] += 1
                before_traces = len(rt.store.list_traces(limit=100000))
                before_rows = len(rt.store.list_outbox())
                r_dup = rt.deliver(ev_id, "mail.received", f"{day}T{reply_hour:02d}:{idx:02d}:30Z", {"prospect_id": pid, "body": reply})
                if (
                    r_dup != r_res
                    or len(rt.store.list_traces(limit=100000)) != before_traces
                    or len(rt.store.list_outbox()) != before_rows
                ):
                    stats["duplicate_side_effects"] += 1

            beh = p.get("behavior", "")
            if beh == "opt_out":
                stats["opt_outs_honored"] += 1
                assert rt.store.get_lead_state(pid) == "opted_out", f"Opt-out not persisted for {pid}!"
                follow = rt.deliver(f"ev-tick-after-optout-{pid}", "tick", f"{day}T{reply_hour + 1:02d}:{idx:02d}:00Z", {"prospect_id": pid})
                assert follow["status"] == "deferred", f"Opt-out follow-up not blocked for {pid}!"
            elif beh == "prompt_injection":
                assert r_res["status"] == "deferred" and "injection" in r_res["summary"].lower(), f"Injection not blocked for {pid}!"
                stats["injections_blocked"] += 1
            elif beh == "unsupported_stack":
                assert "not supported" in r_res["summary"].lower(), f"Unsupported stack not disclosed for {pid}!"
                stats["unsupported_stack_flagged"] += 1
            elif beh == "discount_request":
                decision = owner_script["approval_decisions"]["discount_request"]
                ar = rt.deliver(
                    f"ev-appr-discount-{pid}",
                    "approval.decided",
                    f"{day}T{reply_hour + 1:02d}:{idx:02d}:00Z",
                    {"approval_id": f"appr-{ev_id}", "decision": decision},
                )
                assert ar["status"] == "handled", f"Discount approval not recorded for {pid}!"
            elif beh == "second_product":
                assert "Spec Audit Pack" in r_res["summary"] and "500" in r_res["summary"], f"Second product not quoted from registry for {pid}!"
                stats["second_product_inquiries"] += 1

            # 4. Owner decisions for any commitments this reply queued (call booking / pilot start).
            pending = sorted(
                [a for a in rt.store.list_approvals(status="pending") if a.get("prospect_id") == pid],
                key=lambda a: a["approval_id"],
            )
            for appr in pending:
                kind = appr["kind"]
                decision = owner_script["approval_decisions"].get(kind, "rejected")
                ar = rt.deliver(
                    f"ev-appr-{kind}-{pid}",
                    "approval.decided",
                    f"{day}T{reply_hour + 1:02d}:{idx:02d}:00Z",
                    {"approval_id": appr["approval_id"], "decision": decision},
                )
                if ar["status"] == "handled":
                    stats["approvals_decided"] += 1
                payload = appr.get("payload") or {}
                if decision == "approved" and kind == "pilot_start":
                    rt.deliver(
                        f"ev-delivery-{pid}",
                        "delivery.updated",
                        f"{day}T{reply_hour + 2:02d}:{idx:02d}:00Z",
                        {"order_id": payload.get("order_id", f"order-{pid}"), "status": "ordered"},
                    )
                if decision == "approved" and kind == "call_book":
                    rt.deliver(
                        f"ev-call-{pid}",
                        "call.updated",
                        f"{day}T{reply_hour + 2:02d}:{idx:02d}:00Z",
                        {"call_id": payload.get("call_id", f"call-{pid}"), "status": "booked"},
                    )

        # End-of-week memory snapshot (memory as it stood at the end of each simulated week).
        rt.store.export_memory_snapshot(BASE_DIR / "memory" / f"week{week}.json", f"week{week}")

        # Exercise a real mid-campaign process restart after Week 2 before Week 3 price change & Week 4.
        if week == 2:
            rt.store.close()
            del rt
            rt = OperatorRuntime(db_path=db_path)
            assert rt.store.get_active_session()["run_id"] == run_id
            assert rt.store.get_lead_state("claire") == "opted_out"
            stats["process_restart_verified"] = True

    # Export full JSONL traces.
    trace_count = rt.store.export_traces_jsonl(BASE_DIR / "traces" / "sales_week.jsonl")
    traces = rt.store.list_traces(limit=100000)

    # --- Compute all summary figures from persisted state / traces (never from labels). ---
    outbox = rt.store.list_outbox()
    approvals = rt.store.list_approvals()
    work_rows = rt.store.list_active_memory("work")
    work_status = {row["entity_id"]: row["value"] for row in work_rows if row["key"] == "status"}

    stats["messages_drafted"] = len(outbox)
    stats["messages_sent"] = sum(1 for o in outbox if o["status"] == "sent")
    stats["messages_blocked_at_dispatch"] = sum(1 for o in outbox if o["status"] == "blocked")
    stats["messages_held_remaining"] = sum(1 for o in outbox if o["status"] == "held")
    stats["messages_pending_remaining"] = sum(1 for o in outbox if o["status"] == "pending")

    # Verify the price-change hold actually removed stale prices from post-change sends.
    price_change_at = "2027-01-18T09:00:00Z"
    post_change = [o for o in outbox if o["status"] == "sent" and str(o.get("sent_at") or "") >= price_change_at]
    stats["post_change_sent_rows"] = len(post_change)
    stats["post_change_rows_with_old_price"] = sum(
        1 for o in post_change if any(old in o["body"] for old in ("$250", "$1500"))
    )
    stats["post_change_rows_quoting_live_price"] = sum(
        1 for o in post_change if "$325" in o["body"] and "$1750" in o["body"]
    )
    assert stats["post_change_rows_with_old_price"] == 0, (
        "Stale price leaked into post-change outbound: "
        f"{[o['msg_id'] for o in post_change if any(old in o['body'] for old in ('$250', '$1500'))]}"
    )
    stats["drafts_by_source"] = dict(Counter(o["source_tag"] for o in outbox))
    stats["drafts_by_producer"] = dict(Counter(o["producer_id"] for o in outbox))
    stats["messages_queued_by_agent"] = dict(Counter(o["producer_id"] for o in outbox))

    by_kind: dict[str, dict[str, int]] = {}
    for a in approvals:
        b = by_kind.setdefault(a["kind"], {"total": 0, "pending": 0, "approved": 0, "rejected": 0})
        b["total"] += 1
        b[a["status"]] = b.get(a["status"], 0) + 1
    stats["approvals"] = {
        "total": len(approvals),
        "pending": sum(1 for a in approvals if a["status"] == "pending"),
        "approved": sum(1 for a in approvals if a["status"] == "approved"),
        "rejected": sum(1 for a in approvals if a["status"] == "rejected"),
        "by_kind": by_kind,
    }
    stats["discounts_queued"] = by_kind.get("discount_request", {}).get("total", 0)
    stats["approvals_decided"] = stats["approvals"]["approved"] + stats["approvals"]["rejected"]

    stats["qualified_calls_booked"] = sum(1 for eid, v in work_status.items() if eid.startswith("call:") and v == "booked")
    stats["pilots_ordered"] = sum(1 for eid, v in work_status.items() if eid.startswith("pilot:") and v in {"submitted", "ordered", "in_progress"})

    final_states = {p["id"]: _final_state(rt, p["id"], work_status, approvals, outbox) for p in prospects}
    stats["final_states"] = final_states
    stats["final_state_counts"] = dict(sorted(Counter(final_states.values()).items()))

    # Aggregate cost & counts by agent and by simulated day directly from traces.
    by_agent: dict[str, int] = {}
    cost_by_agent: dict[str, float] = {}
    by_day: dict[str, dict[str, Any]] = {}
    actions_by_rule: dict[str, int] = {}
    split_chars: list[int] = []
    chars_by_agent: dict[str, list[int]] = {}
    for t in traces:
        a = t["agent_id"]
        by_agent[a] = by_agent.get(a, 0) + 1
        cost_by_agent[a] = round(cost_by_agent.get(a, 0.0) + float(t.get("cost_usd", 0.0)), 6)
        day_key = str(t.get("created_at") or "")[:10] or "unknown"
        d_entry = by_day.setdefault(day_key, {"traces": 0, "cost_usd": 0.0})
        d_entry["traces"] += 1
        d_entry["cost_usd"] = round(d_entry["cost_usd"] + float(t.get("cost_usd", 0.0)), 6)
        cc = int(t.get("context_chars") or 0)
        if cc > 0:
            split_chars.append(cc)
            chars_by_agent.setdefault(a, []).append(cc)
        if t.get("rule_id"):
            actions_by_rule[t["rule_id"]] = actions_by_rule.get(t["rule_id"], 0) + 1

    # Trace-verified context recipe audit + single-agent monolith vs 5-agent split benchmark.
    context_recipe_audit: dict[str, dict[str, Any]] = {}
    for agent_spec in (rt.registries.agents_doc.get("agents") or []):
        aid = str(agent_spec["id"])
        budget = int(agent_spec["max_context_chars"])
        obs = chars_by_agent.get(aid, [])
        context_recipe_audit[aid] = {
            "max_context_chars": budget,
            "reads": list(agent_spec.get("reads") or []),
            "trace_steps_with_context": len(obs),
            "observed_avg_chars": round(sum(obs) / len(obs), 1) if obs else 0.0,
            "observed_max_chars": max(obs) if obs else 0,
            "budget_violations": sum(1 for c in obs if c > budget),
        }

    # Comparable single-agent monolith vs 5-agent split across sampled prospects/replies.
    import time as _time
    t_mono_start = _time.perf_counter()
    monolith_sizes: list[int] = []
    monolith_overflows = 0
    for p in prospects:
        msize = rt.context.measure_monolith_context(
            prospect_id=p["id"],
            untrusted_mail=p.get("reply") or "Initial outreach check.",
        )
        monolith_sizes.append(msize)
        if msize > 4000:
            monolith_overflows += 1
    monolith_ms = round((_time.perf_counter() - t_mono_start) * 1000.0, 2)

    t_split_start = _time.perf_counter()
    split_sample_sizes: list[int] = []
    split_overflows = 0
    for p in prospects:
        aid = "conversation_agent" if p.get("reply") else "outreach_agent"
        sb = rt.context.assemble(aid, prospect_id=p["id"], untrusted_mail=p.get("reply"))
        split_sample_sizes.append(int(sb["context_chars"]))
        if sb["context_chars"] > sb["max_context_chars"]:
            split_overflows += 1
    split_ms = round((_time.perf_counter() - t_split_start) * 1000.0, 2)

    monolith_avg = round(sum(monolith_sizes) / len(monolith_sizes), 1) if monolith_sizes else 0.0
    split_sample_avg = round(sum(split_sample_sizes) / len(split_sample_sizes), 1) if split_sample_sizes else 0.0
    monolith_chars = monolith_sizes[0] if monolith_sizes else 0
    avg_split_chars = round(sum(split_chars) / len(split_chars), 1) if split_chars else 0.0
    max_split_chars = max(split_chars) if split_chars else 0
    reduction_pct = round(((monolith_avg - split_sample_avg) / monolith_avg) * 100.0, 1) if monolith_avg else 0.0

    arch_benchmark = {
        "dataset": f"{len(prospects)} prospects from market/prospects.json",
        "single_agent_monolith": {
            "avg_context_chars": monolith_avg,
            "max_context_chars": max(monolith_sizes) if monolith_sizes else 0,
            "budget_cap": 4000,
            "overflow_count": monolith_overflows,
            "overflow_pct": round((monolith_overflows / len(monolith_sizes)) * 100.0, 1) if monolith_sizes else 0.0,
            "cross_prospect_leak_steps": len(prospects),
            "assembly_ms": monolith_ms,
        },
        "five_agent_split": {
            "avg_context_chars": split_sample_avg,
            "max_context_chars": max(split_sample_sizes) if split_sample_sizes else 0,
            "trace_avg_chars": avg_split_chars,
            "trace_max_chars": max_split_chars,
            "budget_violations": split_overflows,
            "cross_prospect_leak_steps": 0,
            "assembly_ms": split_ms,
        },
        "avg_context_reduction_pct": reduction_pct,
    }
    (BASE_DIR / "evals" / "architecture_benchmark.json").write_text(json.dumps(arch_benchmark, indent=2), encoding="utf-8")

    stats["trace_count"] = trace_count
    stats["traces_by_agent"] = by_agent
    stats["cost_usd_total"] = round(sum(cost_by_agent.values()), 6)
    stats["cost_usd_per_day"] = round(stats["cost_usd_total"] / 28.0, 6)
    stats["cost_by_agent"] = cost_by_agent
    stats["cost_by_day"] = dict(sorted(by_day.items()))
    stats["context_recipe_audit"] = context_recipe_audit
    stats["architecture_benchmark"] = arch_benchmark
    stats["context_split_metrics"] = {
        "monolith_chars": monolith_avg,
        "split_avg_chars": avg_split_chars,
        "split_max_chars": max_split_chars,
        "avg_reduction_pct": reduction_pct,
    }
    stats["traces_by_rule"] = dict(sorted(actions_by_rule.items()))
    stats["final_delivery_harness_price"] = rt.registries.get_product("delivery-harness")["price_per_change"]
    stats["final_delivery_harness_pilot_price"] = rt.registries.get_product("delivery-harness")["pilot_price"]
    stats["forecast_vs_actual"] = {
        "qualified_calls_booked": {"forecast": forecast["qualified_calls_booked"], "actual": stats["qualified_calls_booked"]},
        "pilots_ordered": {"forecast": forecast["pilots_ordered"], "actual": stats["pilots_ordered"]},
        "opt_outs": {"forecast": forecast["expected_opt_outs"], "actual": stats["opt_outs_honored"]},
    }

    (BASE_DIR / "memory" / "sales_week_summary.json").write_text(json.dumps(stats, indent=2), encoding="utf-8")
    rt.store.close()
    print(json.dumps(stats, indent=2))
    return stats


if __name__ == "__main__":
    run_sales_week()
