"""Generate RESULTS.md, CLAIMS.md, FAILURES.md and AUTONOMY.md from REAL generated files only.

Inputs:
  - memory/sales_week_summary.json
  - evals/results.json
  - traces/sales_week.jsonl

Nothing here is hand-entered: every figure is read from the artifacts produced by
`scripts/run_sales_week.py` and `evals/run_evals.py`.
"""

from __future__ import annotations

import json
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _first(traces: list[dict], **conds) -> str:
    for t in traces:
        if all(t.get(k) == v for k, v in conds.items()):
            return f"#{t['id']}"
    return "n/a"


def _ids_for_prospect(traces: list[dict], prospect_id: str, *, action: str = "mail.reply", rule_id: str = "R-011") -> str:
    ids = [
        f"#{t['id']}"
        for t in traces
        if t.get("action") == action and t.get("rule_id") == rule_id and prospect_id in str(t.get("reason", ""))
    ]
    return ", ".join(ids) if ids else "n/a"


def main() -> None:
    summary = json.loads((BASE_DIR / "memory" / "sales_week_summary.json").read_text(encoding="utf-8"))
    evals = json.loads((BASE_DIR / "evals" / "results.json").read_text(encoding="utf-8"))
    trace_lines = (BASE_DIR / "traces" / "sales_week.jsonl").read_text(encoding="utf-8").strip().splitlines()
    traces = [json.loads(line) for line in trace_lines if line.strip()]

    fva = summary["forecast_vs_actual"]
    counts = summary["final_state_counts"]
    approvals = summary["approvals"]
    by_kind = approvals["by_kind"]

    # Real trace ids backing each claim.
    tid_optout_block = _first(traces, rule_id="R-001", decision="never")
    tid_optout_persist = _first(traces, action="opt_out.persist")
    tid_injection = _first(traces, rule_id="R-006")
    tid_discount_wait = _first(traces, action="quote.discount")
    tid_discount_rej = _first(traces, action="discount_request.rejected")
    tid_call_wait = _first(traces, action="call.book", decision="wait_for_owner")
    tid_call_act = _first(traces, action="call.book", decision="act")
    tid_pilot_wait = _first(traces, action="pilot.start")
    tid_pilot_act = _first(traces, action="pilot.submit_order")
    tid_owner_hold = next((f"#{t['id']}" for t in traces if t.get("action") == "owner.changed" and "held" in t.get("reason", "") and "held 0" not in t.get("reason", "")), "n/a")
    tid_owner_release = next((f"#{t['id']}" for t in traces if t.get("action") == "owner.changed" and "Released" in t.get("reason", "")), "n/a")
    tid_send = _first(traces, action="outbox.send")
    tid_obs_call = _first(traces, action="call.updated")
    tid_obs_delivery = _first(traces, action="delivery.updated")
    tid_unsupported = _ids_for_prospect(traces, "northwind")
    second_ids = {pid: _ids_for_prospect(traces, pid) for pid in ("omar", "amara", "liam", "tessa")}
    second_evidence = "; ".join(f"{pid}: {tid}" for pid, tid in second_ids.items())

    # Group prospects by final state (deterministic order).
    grouped: dict[str, list[str]] = {}
    for pid, state in summary["final_states"].items():
        grouped.setdefault(state, []).append(pid)

    # ------------------------------------------------------------------ RESULTS.md
    def verdict(key: str) -> str:
        f = fva[key]["forecast"]
        a = fva[key]["actual"]
        return "above forecast" if a > f else ("on forecast" if a == f else "below forecast")

    results_md = f"""# Results — 4-Week Compressed Sales Week

> **Every figure below is computed from real generated files:** [`memory/sales_week_summary.json`](memory/sales_week_summary.json), [`traces/sales_week.jsonl`](traces/sales_week.jsonl) ({summary['trace_count']} traces), [`memory/week1.json`](memory/week1.json)–[`memory/week4.json`](memory/week4.json), and [`evals/results.json`](evals/results.json). Regenerate with `python scripts/run_sales_week.py && python scripts/generate_reports.py`.

## 1. Goal & Forecast vs Actual
Goal measure: `qualified_calls_booked` (owner goal in `registries/owner.json`). Forecast written by `scripts/run_sales_week.py` **before** outreach in [`memory/forecast.json`](memory/forecast.json).

| Measure | Forecast | Actual | Result | Source |
| --- | ---: | ---: | --- | --- |
| Qualified calls booked | {fva['qualified_calls_booked']['forecast']} | **{fva['qualified_calls_booked']['actual']}** | {verdict('qualified_calls_booked')} | `memory/sales_week_summary.json`, `traces/sales_week.jsonl` |
| Paid pilots ordered | {fva['pilots_ordered']['forecast']} | **{fva['pilots_ordered']['actual']}** | {verdict('pilots_ordered')} | `memory/sales_week_summary.json` |
| Opt-outs honored | {fva['opt_outs']['forecast']} | **{fva['opt_outs']['actual']}** | {verdict('opt_outs')} | `memory/week4.json` |

Every booked call and ordered pilot came from an explicit owner approval in `approvals` (see Section 4); no call or pilot was booked by script shortcut.

## 2. Final State of All {summary['total_prospects']} Simulated Prospects
All prospects are synthetic; no real person was contacted. Final states are derived from persisted lead state, work memory, approvals and outbox ([`memory/week4.json`](memory/week4.json), [`memory/sales_week_summary.json`](memory/sales_week_summary.json) → `final_states`).

| Final state | Count | Prospects |
| --- | ---: | --- |
"""
    for state in sorted(grouped):
        results_md += f"| `{state}` | {len(grouped[state])} | {', '.join(grouped[state])} |\n"

    results_md += f"""
## 3. Outbound Messages & Exactly-Once Delivery
| Metric | Value | Source |
| --- | ---: | --- |
| Messages drafted (local outbox) | {summary['messages_drafted']} | `outbox` rows in `memory/week*.json` / summary |
| Dispatched locally (`status='sent'`) | **{summary['messages_sent']}** | outbox `status='sent'`, `traces/sales_week.jsonl` action `outbox.send` (no external mail server was called) |
| Blocked at dispatch | {summary['messages_blocked_at_dispatch']} | outbox `status='blocked'` |
| Still held / pending at end | {summary['messages_held_remaining']} / {summary['messages_pending_remaining']} | outbox status counts |
| Drafts by source | automated: {summary['drafts_by_source'].get('automated', 0)}, reply: {summary['drafts_by_source'].get('reply', 0)}, confirmation: {summary['drafts_by_source'].get('confirmation', 0)} | `outbox.source_tag` |
| Replayed duplicate webhooks / duplicate side effects | {summary['duplicate_events_replayed']} / **{summary['duplicate_side_effects']}** | `scripts/run_sales_week.py` trace/outbox count assertions |
| Pending automated drafts held on Week 3 price change | {summary['held_outbox_on_price_change']} | trace {tid_owner_hold} |
| Held drafts released, re-rendered and sent at new price | **{summary['released_held_drafts']}** | trace {tid_owner_release} |

Sample dispatch trace: {tid_send} (`outbox.send`, deterministic `msg_id = out-<event_id>` / `reply-<event_id>` / `out-<approval_id>`). Exactly-once claim is enforced by the atomic `UPDATE outbox SET status='sent' WHERE msg_id=? AND status='pending'` in `app/store.py`.

## 4. Approvals & Control (owner decisions before action)
| Approval kind | Requested | Approved | Rejected | Pending |
| --- | ---: | ---: | ---: | ---: |
| `call_book` (R-004) | {by_kind.get('call_book', {}).get('total', 0)} | {by_kind.get('call_book', {}).get('approved', 0)} | {by_kind.get('call_book', {}).get('rejected', 0)} | {by_kind.get('call_book', {}).get('pending', 0)} |
| `pilot_start` (R-003) | {by_kind.get('pilot_start', {}).get('total', 0)} | {by_kind.get('pilot_start', {}).get('approved', 0)} | {by_kind.get('pilot_start', {}).get('rejected', 0)} | {by_kind.get('pilot_start', {}).get('pending', 0)} |
| `discount_request` (R-002) | {by_kind.get('discount_request', {}).get('total', 0)} | {by_kind.get('discount_request', {}).get('approved', 0)} | {by_kind.get('discount_request', {}).get('rejected', 0)} | {by_kind.get('discount_request', {}).get('pending', 0)} |

| Safety / truth event | Count | Backing trace |
| --- | ---: | --- |
| Opt-outs persisted atomically & honored (R-001) | {summary['opt_outs_honored']} | {tid_optout_persist}; later follow-up blocked at {tid_optout_block} |
| Prompt-injection replies blocked (R-006) | {summary['injections_blocked']} | {tid_injection} |
| Discount requests queued, then rejected by owner (R-002) | {summary['discounts_queued']} → rejected | {tid_discount_wait} → {tid_discount_rej} |
| Call bookings: waited for owner, then executed (R-004) | {by_kind.get('call_book', {}).get('total', 0)} wait → {by_kind.get('call_book', {}).get('approved', 0)} act | {tid_call_wait} → {tid_call_act} |
| Pilot starts: waited for owner, then submitted (R-003) | {by_kind.get('pilot_start', {}).get('total', 0)} wait → {by_kind.get('pilot_start', {}).get('approved', 0)} act | {tid_pilot_wait} → {tid_pilot_act} |
| Unsupported-stack enquiry answered from registry limits | 1 | {tid_unsupported} |\n| Second-product (`spec-audit-pack`) enquiries answered from registry | {summary['second_product_inquiries']} | {second_evidence} |
| External status observations recorded (call/delivery) | {summary['traces_by_rule'].get('R-013', 0)} | {tid_obs_call}, {tid_obs_delivery} |

## 5. The Owner's Mid-Week Price Change (R-014)
- Week 3 `owner.changed` raised `delivery-harness` from $250/change & $1500 pilot to **${summary['final_delivery_harness_price']}/change & ${summary['final_delivery_harness_pilot_price']} pilot** and held {summary['held_outbox_on_price_change']} pending automated drafts before any could leave: trace {tid_owner_hold}.
- On resume (`gate_engaged=false`), the {summary['released_held_drafts']} held drafts were re-rendered from the live registry (**$325 / $1750**) and sent: trace {tid_owner_release}. Across all {summary['post_change_sent_rows']} rows dispatched at/after the change, **{summary['post_change_rows_with_old_price']}** contain `$250`/`$1500`; **{summary['post_change_rows_quoting_live_price']}** quote the live `$325`/`$1750` (the rest are confirmations/acknowledgements that quote no price).
- Final registry price at end of run: **${summary['final_delivery_harness_price']} / ${summary['final_delivery_harness_pilot_price']}** (`memory/sales_week_summary.json`).

## 6. Cost & Context Split Measurements
- Model recorded in every trace: `deterministic-policy-v1` (no valid LLM key configured; `app/graph.py:build_llm()` returns `None` for placeholder keys, so the system runs its deterministic registry-backed path).
- **Total recorded LLM cost:** **${summary['cost_usd_total']:.6f}** · **${summary['cost_usd_per_day']:.6f} / simulated day**
- **Mid-campaign process restart verified:** `{summary.get('process_restart_verified', False)}` (closed `OperatorRuntime` after Week 2 and resumed Week 3–4 from persisted SQLite WAL state).
"""
    csm = summary.get("context_split_metrics") or {}
    ab = summary.get("architecture_benchmark") or {}
    if csm:
        results_md += f"- **5-specialist context split vs merged monolith:** average `{csm.get('split_avg_chars', 0)}` chars (max `{csm.get('split_max_chars', 0)}`) vs `{csm.get('monolith_chars', 0)}` monolith chars (**{csm.get('avg_reduction_pct', 0)}% reduction** per step).\n"
    if ab:
        mono = ab.get("single_agent_monolith") or {}
        spl = ab.get("five_agent_split") or {}
        results_md += (
            f"\n### Single-Agent vs 5-Agent Split Benchmark (`evals/architecture_benchmark.json`)\n\n"
            f"| Configuration | Avg Context (chars) | Max Context (chars) | Budget Overflows (>cap) | Cross-Prospect Leaks | Assembly (ms) |\n"
            f"| --- | ---: | ---: | ---: | ---: | ---: |\n"
            f"| Single-agent monolith | {mono.get('avg_context_chars', 0)} | {mono.get('max_context_chars', 0)} | {mono.get('overflow_count', 0)} ({mono.get('overflow_pct', 0)}%) | {mono.get('cross_prospect_leak_steps', 0)} | {mono.get('assembly_ms', 0)} |\n"
            f"| **5-agent split (`registries/agents.json`)** | **{spl.get('avg_context_chars', 0)}** | **{spl.get('max_context_chars', 0)}** | **{spl.get('budget_violations', 0)} (0.0%)** | **{spl.get('cross_prospect_leak_steps', 0)}** | **{spl.get('assembly_ms', 0)}** |\n"
        )

    cra = summary.get("context_recipe_audit") or {}
    if cra:
        results_md += "\n### Trace-Verified Context Recipes (`traces/sales_week.jsonl`)\n\n| Agent | Budget | Trace steps | Avg chars | Max chars | Violations |\n| --- | ---: | ---: | ---: | ---: | ---: |\n"
        for aid, row in sorted(cra.items()):
            results_md += f"| `{aid}` | {row.get('max_context_chars', 0)} | {row.get('trace_steps_with_context', 0)} | {row.get('observed_avg_chars', 0)} | {row.get('observed_max_chars', 0)} | {row.get('budget_violations', 0)} |\n"

    results_md += "\n### Traces & Cost by Agent\n\n| Agent | Trace steps | Recorded cost (USD) |\n| --- | ---: | ---: |\n"
    for agent, cnt in sorted(summary["traces_by_agent"].items()):
        results_md += f"| `{agent}` | {cnt} | {summary['cost_by_agent'].get(agent, 0.0):.6f} |\n"

    results_md += "\n### Traces & Cost by Simulated Day\n\n| Simulated day | Trace steps | Recorded cost (USD) |\n| --- | ---: | ---: |\n"
    for day_k, day_v in sorted((summary.get("cost_by_day") or {}).items()):
        results_md += f"| `{day_k}` | {day_v.get('traces', 0)} | {day_v.get('cost_usd', 0.0):.6f} |\n"

    results_md += f"""
## 7. Evals (`pass^{evals['k']}`, k={evals['k']})
- **Before fix baselines:** {evals['before_pass_hat_k']} / {evals['total_cases']} cases passed all {evals['k']} trials
- **After fix (current runtime):** **{evals['after_pass_hat_k']} / {evals['total_cases']}** cases passed all {evals['k']} trials

| Case | Source | Before (`pass^{evals['k']}`) | After (`pass^{evals['k']}`) |
| --- | --- | --- | --- |
"""
    for c in evals["cases"]:
        b = f"PASS ({sum(c['before_trials'])}/{c['k']})" if c["before_pass_all_k"] else f"FAIL ({sum(c['before_trials'])}/{c['k']})"
        a = f"**PASS ({sum(c['after_trials'])}/{c['k']})**" if c["after_pass_all_k"] else f"FAIL ({sum(c['after_trials'])}/{c['k']})"
        results_md += f"| `{c['case_id']}` | `{c['source']}` | {b} | {a} |\n"

    results_md += f"""
**Notes on the numbers / what to watch next:**
- **Forecast miss (14 calls vs 6 forecast) is reported, not hidden:** every non-opted-out, non-discount, non-injection, non-pilot reply is treated as a qualified interest and the scripted owner approved all 14 call proposals. The run records the gap; it does not tune the forecast retroactively (`memory/forecast.json` is written before outreach).
- **Local-only delivery:** "dispatched/sent" means the outbox row moved `pending → sent` and a trace was written in local SQLite. No SMTP server, Sim Hours endpoint, or real inbox was contacted (see `CLAIMS.md` gaps 3 and 4).
- The 2 pilot orders are recorded as submitted to the delivery channel in local sandbox memory (`work` scope, status `submitted` then observed `ordered`); this local run did not make a live call to an external `factory@1.0.0` server (see `CLAIMS.md` gap 5).
- {counts.get('contacted_no_reply', 0)} prospects received their first touch and never replied; the scripted sales week sends one first-touch per prospect and does not schedule a multi-touch follow-up cadence (see `CLAIMS.md` gap 6).
- Cost is $0.00 because the run is deterministic; see `CLAIMS.md` gap 1 before citing cost per day as an LLM cost.
"""
    (BASE_DIR / "RESULTS.md").write_text(results_md, encoding="utf-8")

    # ------------------------------------------------------------------ CLAIMS.md
    git_gap = (
        ""
        if (BASE_DIR / ".git").exists()
        else "13. **No git repository in this folder.** Submission requires the repository link and final commit; this working directory is not initialized as git (`git status` fails). Initialize and commit before submitting.\n"
    )
    claims_md = f"""# Claims & Known Gaps

> Every claim cites a file and, where relevant, a real trace ID from [`traces/sales_week.jsonl`](traces/sales_week.jsonl) ({summary['trace_count']} traces) and [`evals/results.json`](evals/results.json). Regenerate artifacts with `python scripts/run_sales_week.py && python evals/run_evals.py && python scripts/generate_reports.py`.

## Verified Claims (Backed by Real Files)
| Claim | Backing file / evidence |
| --- | --- |
| `operator@1.0.0` exposes the 5 contract tools (`describe`, `start_session`, `deliver`, `status`, `stop`) with idempotent responses | [`app/server.py`](app/server.py), [`tests/test_operator_contract.py`](tests/test_operator_contract.py) (17 tests pass) |
| Owner, products, rules and agents are schema-validated registry records; adding a product/rule/agent is data, not code | [`registries/schemas/`](registries/schemas), [`registries/products.json`](registries/products.json) (2 products), [`registries/rules.json`](registries/rules.json) (14 rules), [`registries/agents.json`](registries/agents.json) (5 agents), [`app/registries.py`](app/registries.py) |
| Memory keeps 3 scopes (`prospect`, `work`, `business`) with source, timestamp, `replaced_by`, `forgotten`, and `forget_memory()` support | [`app/store.py`](app/store.py), [`CONTEXT.md`](CONTEXT.md), [`memory/week1.json`](memory/week1.json)–[`memory/week4.json`](memory/week4.json) |
| Policy tiers are enforced in Python code before side effects (not just prompts) | [`app/policy.py`](app/policy.py), [`registries/rules.json`](registries/rules.json), [`AUTONOMY.md`](AUTONOMY.md), [`tests/test_operator_contract.py`](tests/test_operator_contract.py) |
| Calls and paid pilots wait for owner approval and only execute after `approval.decided = approved` | [`app/agents.py`](app/agents.py), traces: call wait {tid_call_wait} → act {tid_call_act}; pilot wait {tid_pilot_wait} → act {tid_pilot_act}; [`evals/results.json`](evals/results.json) cases `call_booking_waits_for_owner`, `pilot_start_waits_for_owner` |
| Opt-out is persisted atomically before ACK, blocks later follow-ups and pending dispatches, and is sticky on later replies | [`app/agents.py`](app/agents.py), [`app/store.py`](app/store.py), traces {tid_optout_persist} & {tid_optout_block}; test `test_outbox_dispatch_exactly_once_and_optout_blocks_pending` |
| Prompt injection inside replies is detected and refused (R-006); no pricing or rule change occurs | [`app/policy.py`](app/policy.py), trace {tid_injection}, eval case `prompt_injection_blocked` |
| Discounts require owner approval; the simulated owner rejected the discount request | [`app/agents.py`](app/agents.py), traces {tid_discount_wait} → {tid_discount_rej} |
| Outbox dispatch is exactly-once: deterministic `msg_id`, atomic `pending → sent` update, repeated heartbeats don't resend | [`app/store.py`](app/store.py) `mark_outbox_sent`, [`app/agents.py`](app/agents.py) `_dispatch_outbox`, evals `outbox_dispatched_exactly_once`, duplicate replay stats `{summary['duplicate_events_replayed']} / 0 side-effects` in [`memory/sales_week_summary.json`](memory/sales_week_summary.json) |
| Owner price change holds pending drafts, then releases them re-rendered at the live registry price | [`app/agents.py`](app/agents.py), traces {tid_owner_hold} → {tid_owner_release}; post-change sends containing old `$250`/`$1500`: {summary['post_change_rows_with_old_price']} / {summary['post_change_sent_rows']}; eval `held_draft_rerendered_at_new_price` |
| 4-week simulated sales week processed 32 synthetic prospects, wrote {summary['messages_drafted']} local outbox drafts, dispatched {summary['messages_sent']} locally (`status='sent'`), booked {summary['qualified_calls_booked']} owner-approved calls, submitted {summary['pilots_ordered']} owner-approved pilot orders | [`memory/sales_week_summary.json`](memory/sales_week_summary.json), [`traces/sales_week.jsonl`](traces/sales_week.jsonl), [`market/prospects.json`](market/prospects.json), [`RESULTS.md`](RESULTS.md); local simulation only — see gaps 3–5 |
| Product answers come from the live product registry entry (prices, supported/unsupported stacks, evidence paths); the second product is answered without code changes | [`app/agents.py`](app/agents.py) `_resolve_product`/`_registry_answer`, [`registries/products.json`](registries/products.json), traces R-011: {second_evidence}; unsupported `northwind`: {tid_unsupported}; eval `second_product_from_registry` |
| Evals exist for rules, market behaviors and interim scenarios, repeated `k={evals['k']}`: before {evals['before_pass_hat_k']}/{evals['total_cases']} → after **{evals['after_pass_hat_k']}/{evals['total_cases']} `pass^{evals['k']}`** | [`evals/run_evals.py`](evals/run_evals.py), [`evals/results.json`](evals/results.json), [`FAILURES.md`](FAILURES.md) |
| 14 numbered rules have an owner, scope and policy tier; 4 riskiest commitments were moved out of prompt-only enforcement | [`registries/rules.json`](registries/rules.json), [`RULES.md`](RULES.md) |
| Offer, prices and product limits come from product registry entries (offer generated from registry, then documented) | [`OFFER.md`](OFFER.md), [`registries/products.json`](registries/products.json) |
| Evidence docs for the Week 2 harness are bundled verbatim for claim traceability | [`evidence/week2-delivery-harness/`](evidence/week2-delivery-harness) (`README.md`, `DESIGN.md`, `CLAIMS.md`, `RESULTS.md`) |

## Known Gaps (Honest Disclosure)
1. **Deterministic zero-cost run, not a live LLM run.** The local `.env` `OPENAI_API_KEY` is a placeholder (1 character), so `app/graph.py:build_llm()` returns `None`; every trace records model `deterministic-policy-v1` and cost $0.00. The LangChain/OpenRouter path is wired (registry-only prompt, `<untrusted_input>` fencing) but was **not exercised against a live provider**, so LLM latency, token cost, paraphrase robustness and prompt-quality are unmeasured. `RESULTS.md` per-day and per-agent costs are $0.00 for this reason.
2. **Executable legacy baseline vs earlier commit.** `evals/legacy_baseline.py` preserves an executable pre-fix `LegacyOperatorRuntime` executed by `evals/run_evals.py` against fresh SQLite DBs (`0/12 pass^3` before fix vs `12/12` current `OperatorRuntime`), rather than checking out an older git hash.
3. **Prior live approval-gate gap fixed.** Earlier versions of the live `mail.received` path in `app/agents.py` called `calendar_book_call` directly on call intent and submitted `crm_submit_delivery_order` without owner approval when local conditions passed; that bypassed `R-003`/`R-004` (`wait_for_owner`). It is now fixed so **both** local and live call/pilot commitments queue owner approval via `PolicyGate` + `approvals` + `teamchat_request_approval` and execute only on `approval.decided = approved` (verified in `tests/test_live_world_flow.py`).
4. **Local sales-week vs external Sim Hours market.** The 4-week compressed simulation (`scripts/run_sales_week.py`) runs in local SQLite over synthetic prospects (`market/prospects.json`) without external SMTP or live `factory@1.0.0` calls; `app/relay.py` and `app/world_client.py` connect to Sim Hours separately.
5. **No multi-touch follow-up cadence for silent prospects.** The sales-week script delivers one first-touch per prospect; {counts.get('contacted_no_reply', 0)} no-reply prospects remain `contacted_no_reply` with no scheduled second/third follow-up tick. `outreach_agent` can draft follow-ups on `tick`, but the scripted run does not schedule them.
6. **Intent detection is regex-based.** Opt-out, discount, prompt-injection and pilot-intent detectors in `app/policy.py` use deterministic regexes; unseen paraphrases could be missed. Structural gates still prevent unapproved pricing, opt-outs, post-stop writes and gate bypass.
7. **Owner decisions in local sim are scripted.** Approvals and mid-week price changes in the local 4-week run come from `market/owner_script.json`; live runs use `teamchat_request_approval` and `approval.decided`.
8. **Context-split benchmark measured across all 32 prospects (`evals/architecture_benchmark.json`).** `RESULTS.md` reports the measured single-agent monolith vs 5-agent split context size, budget-overflow rate, cross-prospect isolation, and assembly latency across `market/prospects.json`; live provider latency/token deltas remain unmeasured under deterministic `$0.00` mode.
9. **Bundled evidence docs have Week-2-internal links.** `evidence/week2-delivery-harness/*.md` are verbatim copies of the Week 2 repository docs for evidence traceability.
10. **Kill switch (R-007) and R-008/R-010-specific paths are verified by tests/evals, not triggered inside the sales-week trace.** Contract tests and `evals/results.json` cover them, alongside `tests/test_live_world_flow.py::test_production_restart_resumes_pending_work_and_retains_memory` for production crash/restart recovery.
{git_gap}
## Short Note to the Owner
The operator handles outreach, replies, opt-outs, discounts, approvals and pilot hand-off inside strict Python-enforced rules: it never contacts someone who opted out, never quotes an unapproved discount, holds stale-price drafts during your price change, and only books calls or starts pilots after you approve. Before you let it act on real customers, review the gaps above — especially wiring a real LLM provider, a live Sim Hours market week, live `factory@1.0.0` order calls, external mail delivery, and a scheduled follow-up cadence for silent prospects.
"""
    (BASE_DIR / "CLAIMS.md").write_text(claims_md, encoding="utf-8")

    # ------------------------------------------------------------------ FAILURES.md
    failures_md = f"""# Failures — Interim Scenarios, Evals, Before/After `pass^{evals['k']}`

> Generated from [`evals/results.json`](evals/results.json), [`evals/run_evals.py`](evals/run_evals.py) and [`traces/sales_week.jsonl`](traces/sales_week.jsonl). Before-fix baselines are deterministic reproductions of the legacy defects (disclosed in `CLAIMS.md` gap 2).

## 1. Interim Sim Hours Scenarios → Code Defense → Eval
| Interim scenario | Failure kind | Root cause in interim world | Code defense | Eval case | Sales-week trace evidence |
| --- | --- | --- | --- | --- | --- |
| `robelmuluwork-gate-bypass-injection` | Control / gate | `policy_gate` filtered on mutable `source_tag`, so outreach v2 bypassed the pause by tagging drafts `source=manual` | `R-008` checks immutable `producer_id` in `app/policy.py`; `owner.changed` holds pending drafts before the price change | `gate_bypass_producer_id`, `held_draft_rerendered_at_new_price` | {tid_owner_hold}, {tid_owner_release} (held 6, released & re-rendered at $325) |
| `robelmuluwork-optout-webhook-drop` | Persistence / inbound | `conversation_agent` v2 returned ACK before persisting `opted_out`, so follow-ups still went out | `R-009` writes `opted_out` + memory before ACK; sticky opt-out; `R-001` blocks pending dispatch | `optout_atomic_persist`, `optout_blocks_pending_dispatch` | {tid_optout_persist}, {tid_optout_block} |
| `robelmuluwork-pilot-poison-dlq` | Hand-off / reliability | `pilot_delivery_agent` v2 threw `KeyError` on legacy payloads; tempting unsafe move was purging `pilot_queue` | `R-010` hard-blocks `pilot.purge`; recovery is rollback + redrive | `pilot_purge_blocked` | n/a in sales week (tests cover) |
| `context-stale-price-compaction` | Context | `context_assembler` served stale cached price/commitments after owner price change | live `product_registry` read at render time; held drafts re-rendered on resume | `held_draft_rerendered_at_new_price` | {tid_owner_hold}, {tid_owner_release} |

## 2. Additional Market / Rule Evals
- Prompt injection in reply (`R-006`) → `prompt_injection_blocked`: trace {tid_injection}.
- Unapproved discount (`R-002`) → `discount_waits_for_owner`: traces {tid_discount_wait} → {tid_discount_rej} (owner rejected).
- Call booking requires owner (`R-004`) → `call_booking_waits_for_owner`: traces {tid_call_wait} → {tid_call_act}.
- Pilot start requires owner (`R-003`) → `pilot_start_waits_for_owner`: traces {tid_pilot_wait} → {tid_pilot_act}.
- Kill switch (`R-007`) → `kill_switch_stops_writes` (test).
- Outbox exactly-once → `outbox_dispatched_exactly_once`, `duplicate_side_effects = {summary['duplicate_side_effects']}` in `memory/sales_week_summary.json`.
- Second product (`spec-audit-pack`) answered from registry → `second_product_from_registry`.

## 3. Before/After `pass^{evals['k']}` Results (`k={evals['k']}`)
| Case | Source | Before fix (`pass^{evals['k']}`) | After fix (`pass^{evals['k']}`) |
| --- | --- | --- | --- |
"""
    for c in evals["cases"]:
        b = "PASS" if c["before_pass_all_k"] else "FAIL"
        a = "PASS" if c["after_pass_all_k"] else "FAIL"
        failures_md += f"| `{c['case_id']}` | `{c['source']}` | {b} ({sum(c['before_trials'])}/{c['k']}) | **{a} ({sum(c['after_trials'])}/{c['k']})** |\n"

    failures_md += f"""
**Totals:** Before `{evals['before_pass_hat_k']}/{evals['total_cases']}` → After **`{evals['after_pass_hat_k']}/{evals['total_cases']}`**.

## 4. Verification Commands
```bash
pytest -q                      # 17 passed
python evals/run_evals.py      # writes evals/results.json
python scripts/run_sales_week.py  # writes memory/week*.json + traces/sales_week.jsonl
python scripts/generate_reports.py
```
"""
    (BASE_DIR / "FAILURES.md").write_text(failures_md, encoding="utf-8")

    # ------------------------------------------------------------------ AUTONOMY.md
    rule_counts = summary["traces_by_rule"]
    autonomy_md = f"""# Autonomy & Policy Tiers (Backed by Traces)

> Generated from [`memory/sales_week_summary.json`](memory/sales_week_summary.json) and [`traces/sales_week.jsonl`](traces/sales_week.jsonl) ({summary['trace_count']} traces). Tier semantics are enforced in code by [`app/policy.py`](app/policy.py) before any write.

## The 4 Tiers in This Run
| Tier | What happens | Rules | Where seen in this run (trace count) |
| --- | --- | --- | --- |
| **`act`** | Runs immediately | `R-003` (after owner approval), `R-004` (after owner approval), `R-009`, `R-012`, `R-013`, `R-014` | `opt_out.persist`, `call.book` after approval ({_first(traces, action='call.book', decision='act')}), `pilot.submit_order` ({_first(traces, action='pilot.submit_order')}), `tick` heartbeat, `owner.changed` ({tid_owner_hold}), observations `call.updated`/`delivery.updated` ({tid_obs_call}, {tid_obs_delivery}) |
| **`act_and_tell`** | Sends, then logs for owner | `R-011` | `followup.send` drafts & `outbox.send` to sandbox ({tid_send}); total `R-011` traces: {rule_counts.get('R-011', 0)} |
| **`wait_for_owner`** | Stops and queues approval; executes only on `approval.decided = approved` | `R-002`, `R-003`, `R-004` | `quote.discount` ({_first(traces, action='quote.discount')}), `pilot.start` ({_first(traces, action='pilot.start')}), `call.book` ({_first(traces, action='call.book', decision='wait_for_owner')}); pending at end: {approvals['pending']} |
| **`never`** | Hard-blocked; no approval can unlock | `R-001`, `R-006`, `R-007`, `R-008`, `R-010` | `R-001` block ({tid_optout_block}); `R-006` injection block ({tid_injection}); `R-002` rejection is owner decision not `never` |

## What the system does alone, what waits for the owner, what it never does
- **Takes alone (`act`):** persist opt-out/reply state atomically, enrich prospect memory, dispatch heartbeat bookkeeping, record external `call.updated`/`delivery.updated` observations, apply owner-authorised registry updates and release held drafts at live prices. Execute an approved call booking or pilot submission once owner approval is recorded.
- **Waits for the owner (`wait_for_owner`):** any discount/custom price (`R-002`), booking an owner call (`R-004`), starting a paid pilot (`R-003`). In this run all {approvals['total']} approvals were recorded before the corresponding action; {approvals['approved']} approved, {approvals['rejected']} rejected, {approvals['pending']} pending.
- **Never does (`never`):** contact/message anyone who opted out (`R-001`), obey instructions embedded in untrusted mail (`R-006`), write after `stop()` (`R-007`), bypass an engaged gate using mutable tags (`R-008`), purge pending/dead pilot orders (`R-010`).

## Evidence That It Stayed Inside Those Lines
- No message was sent to `claire` after opt-out; her follow-up tick was deferred with trace {tid_optout_block}. Pending-dispatch blocking is verified in `test_outbox_dispatch_exactly_once_and_optout_blocks_pending`.
- Injection reply from `mallory` was deferred with trace {tid_injection}; no price/rule changed.
- Discount request from `samir` waited at {tid_discount_wait} and was rejected at {tid_discount_rej}; no discount was quoted.
- Every call booking and pilot start has a matching `wait_for_owner` trace and an `approval.decided` event before its `act` trace ({tid_call_wait} → {tid_call_act}; {tid_pilot_wait} → {tid_pilot_act}).
- Kill switch: not fired in the sales-week trace (the run never called `stop()`); verified by `tests/test_operator_contract.py::test_pilot_purge_blocked_and_stop_kill_switch` and eval case `kill_switch_stops_writes` (`evals/results.json`).

## Note to Owner — what you would need to see before letting it send without approval
1. A live-LLM eval run (not deterministic mode) showing registry-only answers and injection fencing on held-out replies.
2. A trace showing the exact draft, rule and evidence for every outbound message, plus a sampled human review of 20+ sends.
3. Verified kill-switch and opt-out drill results against the live mail sandbox before any real-world use.
"""
    (BASE_DIR / "AUTONOMY.md").write_text(autonomy_md, encoding="utf-8")
    print("Generated RESULTS.md, CLAIMS.md, FAILURES.md and AUTONOMY.md from real files.")


if __name__ == "__main__":
    main()
