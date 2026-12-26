# Architecture — The Operator Agent (`operator@1.0.0`)

## 1. Overview
The Operator Agent is a persistent, registry-driven, multi-agent sales system built with **Python 3.12**, **FastMCP (Streamable HTTP + Relay)**, **LangChain + LangGraph**, and **SQLite (WAL mode)**. `app/server.py` exposes the 5 required `operator@1.0.0` tools (`describe`, `start_session`, `deliver`, `status`, `stop`); accepted events enter a 5-specialist LangGraph `StateGraph` (`lead_router → {lead_agent, research_agent, outreach_agent, conversation_agent, pilot_delivery_agent} → policy_gate → END`) in `app/graph.py` backed by `OperatorCoordinator` (`app/agents.py`). Every side effect is preceded by `PolicyGate` (`app/policy.py`), and every call booking or paid pilot commitment—in both local and live world paths—must obtain owner approval before execution.

```mermaid
flowchart LR
    SH["Sim Hours / Relay"] --> MCP["app/server.py<br/>(operator@1.0.0)"]
    MCP --> LR["app/graph.py: lead_router"]
    LR --> LA["lead_agent"]
    LR --> RA["research_agent"]
    LR --> OA["outreach_agent"]
    LR --> CA["conversation_agent"]
    LR --> PA["pilot_delivery_agent"]
    LA & RA & OA & CA & PA --> PG["policy_gate (app/policy.py)"]
    REG["registries/*.json (validated)"] --> CTX["app/context.py<br/>(budget-enforced recipes)"]
    STR["app/store.py<br/>(SQLite WAL: memory, outbox, approvals, traces)"] --> CTX
    CTX --> LA & RA & OA & CA & PA
    PG -->|"act / act_and_tell"| OUT["outbox / work memory<br/>(atomic exactly-once send)"]
    PG -->|"wait_for_owner"| AQ["approvals queue + teamchat<br/>(pending → owner decision)"]
    AQ -->|"approval.decided = approved"| LA & PA
    PG -->|"never"| BLK["Block + trace"]
```

## 2. Agents & Deliberate Splits
| Agent | Role | Responsibility |
| --- | --- | --- |
| `lead_agent` | Coordinator | Routes `tick`, `mail.received`, `approval.decided`, `owner.changed`, `call.updated`, `delivery.updated`; enforces stop; executes owner-approved call booking. |
| `research_agent` | Enrichment | Refreshes prospect context into `prospect` memory; no send tools. |
| `outreach_agent` | Outbound & cadence | On `tick(prospect_id)`, queues registry-priced first-touch/follow-up drafts into `outbox` behind `PolicyGate`. Heartbeat `tick` dispatches pending drafts. |
| `conversation_agent` | Inbound handler | Handles replies atomically: opt-out, injection detection, discount request, pilot intent, or registry-backed answer + call approval proposal. |
| `pilot_delivery_agent` | Pilot hand-off | After owner-approved `pilot_start`, records pilot order submission and confirmation; tracks `delivery.updated` observations. |

**Why 5 specialist nodes behind one coordinator boundary (context-split savings measured in `RESULTS.md` — see `CLAIMS.md` gap 8):**
- **One `conversation_agent`:** a single email can contain both a question and an opt-out; one handler guarantees `opted_out` is persisted before ACK (no race between separate FAQ/opt-out agents).
- **One `outreach_agent`:** every outbound draft takes the same `outbox → PolicyGate → dispatch` path, which is what makes price holds and pre-send opt-out checks reliable.
- **One `lead_agent` coordinator:** one SQLite transaction boundary and one place to enforce the kill switch and approval state.

## 3. Registries & Single Source of Truth
All business configuration is data in `registries/` and is JSON-Schema validated at load/update by `app/registries.py`:
- `owner.json` — owner id, goal measure (`qualified_calls_booked`), limits.
- `products.json` — 2 products: `delivery-harness`, `spec-audit-pack` (price, pilot price, unit, aliases, summary, supported/unsupported stacks, evidence refs).
- `rules.json` — 14 numbered rules `R-001`–`R-014` with owner, scope, tier, text.
- `agents.json` — 5 agent ids with context recipes (`reads`, `writes`, `excludes`, `max_context_chars`).

`owner.changed` calls `RegistryStore.apply_owner_change` to update product price fields / replace rules/products, bumps `registries.version`, and re-validates schemas. Agent reply text quotes prices, limits, and evidence from the live product entry at render time; adding `spec-audit-pack` required zero Python changes (registry entry + schema fields only).

## 4. Persistence, Memory & Exactly-Once
- **SQLite WAL** (`app/store.py`; tests/sales week use local DB files under `memory/`). Tables: `sessions`, `idempotency`, `lead_state`, `memory_items`, `approvals`, `outbox`, `traces`.
- **Idempotency:** `start_session` (keyed by `run_id`), `deliver` (keyed by `active_run_id:event_id`), and `stop` (keyed by `active_run_id:stop_id`) persist their exact response before returning; replay within a session returns the stored response with no new side effects, while a new run can reuse market event/stop IDs safely.
- **Approvals:** an approval row (`approval_id`, `prospect_id`, `kind`, `payload`, `status`) moves `pending → approved|rejected` once; repeated `approval.decided` on a decided id is ignored (no double booking/ordering).
- **Outbox lifecycle:** `pending → held` (on owner price change), `held → pending` (release + re-render from live registry), `pending → sent` (atomic claim with deterministic `msg_id`, writes `sent_at` + `dispatch_event_id`), `pending → blocked` (policy block with reason). Because `mark_outbox_sent` uses `UPDATE ... WHERE msg_id=? AND status='pending'`, retries/heartbeats cannot double-send.
- **3 memory scopes** (`memory_items`): `prospect` (profile, opt-out, last reply/handling), `work` (call/pilot status + approval id), `business` (session, owner-change audit). Each row carries `source`, `timestamp`, `replaced_by`, `forgotten`; `forget_memory()` excludes forgotten rows from context. Weekly snapshots are exported to `memory/week1.json`–`memory/week4.json`.
- **Idempotent local delivery:** `_dispatch_outbox` re-checks `PolicyGate` for every pending row immediately before claiming it; `R-001` blocks drafts for opted-out prospects, `R-008` blocks automated producers while the gate is engaged. Successful claims write an `outbox.send` trace. (No external mail server is contacted in the local run — `CLAIMS.md` gap 4.)

## 5. Policy Gate, Approvals & Kill Switch
`PolicyGate.check(...)` returns a `PolicyDecision(tier, allowed, rule_id, reason)` and is the single code gate before side effects:
1. `R-007` stop switch → `never`, blocks all handlers before writes.
2. `R-010` pilot-queue purge → `never`.
3. `R-006` injection text → `never`.
4. `R-001` opted-out prospect for mail/commitment actions → `never`.
5. `R-008` engaged gate + immutable automated `producer_id` → `never` (ignores mutable `source_tag`).
6. `R-002` discounts/custom prices → `wait_for_owner`.
7. `R-003`/`R-004` call booking and paid pilot start → `wait_for_owner` unless `owner_approved`, then `act` with the same rule.
8. Standard mail actions → `act_and_tell` (`R-011`); safe internal writes → `act` (`R-012`, `R-013`, `R-014`).

**Approval flow:** `conversation_agent` resolves product from registry aliases, answers registry facts, and queues `call_book` (`appr-call-<event_id>`) for every non-unsupported normal interest. Pilot intent (`detect_pilot_intent`) queues `pilot_start` (`appr-pilot-<event_id>`) and sends only an acknowledgement. On `approval.decided = approved`: `call_book` writes `work:call:<id>` status `booked` and sends confirmation; `pilot_start` writes `work:pilot:<order_id>` status `submitted` and sends confirmation. On rejection: only a rejection trace; no call/order memory or confirmation.

**Price-change flow:** `owner.changed` with prices/gate-on sets `gate_engaged` and holds pending non-manual drafts **before** applying the new registry prices; while engaged, automated sends are blocked by `R-008`. On `{"gate_engaged": false}`, the gate releases, held drafts are re-rendered from the live registry price (for `outreach_agent` drafts) and dispatched exactly-once.

## 6. LLM Integration (LangChain + LangGraph) — honest status
- `app/graph.py` compiles the LangGraph `StateGraph` used for every event and contains `build_llm()` + `draft_reply_with_langchain(...)`. `build_llm()` returns a `ChatOpenAI` client (compatible with OpenRouter via `OPENAI_BASE_URL`, model from `OPERATOR_MODEL`, default `google/gemini-2.5-flash-lite`) only when a plausibly real `OPENAI_API_KEY` is set.
- With a live key, normal Q&A replies go through LangChain with a registry-only system prompt and `<untrusted_input>`-wrapped mail, then pass `_llm_reply_is_safe` (product name + prices must match registry, no invented discounts/amounts) or fall back to the deterministic registry answer. Pilot acks/confirmations and all gated paths remain deterministic templates (not LLM-generated) so approvals and pricing cannot be paraphrased into unsafe commitments.
- In this run the `.env` key is a 1-character placeholder, so `build_llm()` returns `None`, `describe().models == ["deterministic-policy-v1"]`, all traces record `deterministic-policy-v1` and `$0.00`. The live LLM path is **wired but unverified** (`CLAIMS.md` gap 1).
- `operator_graph.py` is a standalone hands-on LangGraph `SqliteSaver` checkpoint + `interrupt()`/`Command(resume=...)` demo (tested by `tests/test_operator_graph_persistence.py`); the production coordinator uses the SQLite tables in `app/store.py` directly for approvals/idempotency.

## 7. Event & File Map
| Path | Role |
| --- | --- |
| `app/server.py` | FastMCP server + `OperatorRuntime` (5 contract tools; `describe` reports live mode/products). |
| `app/agents.py` | Event handlers, registry answers, approval execution, outbox dispatch, price hold/release, observations. |
| `app/policy.py` | 4-tier gate + regex detectors (`detect_opt_out`, `detect_discount_request`, `detect_prompt_injection`, `detect_pilot_intent`) + `wrap_untrusted`. |
| `app/store.py` | SQLite WAL persistence: idempotency, memory scopes, approvals, outbox lifecycle, traces, snapshot/export. |
| `app/context.py` | Per-agent bounded context assembly from registries + memory; `<untrusted_input>` wrap. |
| `app/registries.py` | Schema-validated registry loader/updater. |
| `scripts/run_sales_week.py` | Deterministic 4-week compressed sales cycle driver + summary stats. |
| `scripts/generate_reports.py` | Generates `RESULTS.md`, `CLAIMS.md`, `FAILURES.md`, `AUTONOMY.md` from real generated files. |
| `evals/run_evals.py` | 12 before/after cases × `k=3` (`pass^3`) over a fresh SQLite DB per trial. |
| `tests/` | Contract/adversarial tests (16 total) + standalone LangGraph checkpoint demo tests. |
