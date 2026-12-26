# Context Architecture — Recipes, Budgets & 3-Scope Memory

> **Source of truth:** [`registries/agents.json`](registries/agents.json), implemented in [`app/context.py`](app/context.py), [`app/agents.py`](app/agents.py), and [`app/store.py`](app/store.py).

## 1. Per-Agent Context Recipes & Budget Enforcement
Each step receives only what its recipe allows, preventing cross-prospect leakage, stale prices, and prompt bloat. Recipes are data in `agents.json`; `ContextAssembler.assemble(agent_id, ...)` builds every documented slice (`owner`, `products`, `rules`, `one_prospect_memory`, `prospect_memory`, `work_memory`, `business_memory`, `pilot_orders`, and `<untrusted_input>`-fenced `untrusted_mail`) and `_enforce_budget()` actively truncates oversized inputs (`untrusted_mail` first, then variable memory/list slices) so `context_chars <= max_context_chars` always holds.

| Agent | Max Chars | Reads | Writes | Explicitly Excluded |
| --- | ---: | --- | --- | --- |
| `lead_agent` | 4,000 | `owner`, `products`, `rules`, `work_memory`, `business_memory` | `work_memory`, `traces` | `other_prospect_raw_threads` |
| `research_agent` | 3,000 | `products`, `prospect_memory` | `prospect_memory`, `traces` | `send_tools`, `approval_decisions` |
| `outreach_agent` | 3,000 | `owner`, `products`, `rules`, `one_prospect_memory` | `outbox`, `work_memory`, `traces` | `other_prospects`, `unapproved_discounts` |
| `conversation_agent` | 4,000 | `products`, `rules`, `one_prospect_memory`, `untrusted_mail` | `lead_state`, `prospect_memory`, `outbox`, `approvals`, `traces` | `other_prospects`, `direct_pricing_override` |
| `pilot_delivery_agent` | 3,000 | `products`, `rules`, `pilot_orders` | `work_memory`, `traces` | `queue_purge`, `unapproved_pilots` |

## 2. Single Source of Truth
- Product names, aliases, units, prices, supported/unsupported stacks, and evidence references are **always** read from `registries/products.json` at render time. `_resolve_product(body)` matches registry id/name/aliases; `_registry_answer(product)` quotes the live entry. Adding `spec-audit-pack` was a registry edit plus schema fields (`aliases`, `unit`), not new handler code.
- Rules are read from `registries/rules.json` (`R-001`–`R-014`). Agents are read from `registries/agents.json`.
- When `owner.changed` updates a price, `registries.version` increments; pending automated drafts are held (`status='held'`) **before** the new price is applied so stale-price drafts never leave. On resume, held outreach drafts are re-rendered from the live registry entry (e.g., `$250/$1500` → `$325/$1750`) before exactly-once dispatch.
- When a live LLM is configured, normal replies receive a system prompt with only the matched product registry JSON; the prospect's mail is fenced as untrusted data and the response must pass a registry-fact guard or fall back to the deterministic registry answer.

## 3. 3-Scope Persistent Memory (`memory_items` table)
Every memory record carries `scope`, `entity_id`, `key`, `value_json`, `source`, `timestamp`, `replaced_by`, and `forgotten`:

1. **`prospect`** — per-prospect data: `profile` (company, stack, budget, interest), `last_reply_event`, `last_handling` (e.g., `answered_call_proposed`, `pilot_requested`, `discount_pending_owner`, `injection_blocked`, `answered_unsupported_stack`), `opted_out` flag, etc.
2. **`work`** — status and evidence for commitments: `call:<call_id>` (`status=booked`, `approval_id`) and `pilot:<order_id>` (`status=submitted|ordered`, `approval_id`, `product_id`). Observation events record `call.updated` / `delivery.updated` statuses here (`R-013`).
3. **`business`** — session metadata (`session:run_id`), and `owner.changed` audit records (`registries` entity `change:<event_id>` with changes, held/released/sent counts). Forecast/actuals are persisted as files in `memory/forecast.json` and `memory/sales_week_summary.json`.

Updates mark old rows with `replaced_by` rather than silently overwriting history. `forget_memory()` marks records `forgotten=1` so they stop entering assembled context.

**Exports:** `OperatorStore.export_memory_snapshot(...)` writes `memory/week1.json`–`memory/week4.json` at the end of each simulated week (`label`, `counts`, `lead_state`, `approvals`, `outbox`, `memory_items`), and the final summary includes per-prospect `final_states` derived from persisted state.

## 4. Untrusted Input Fencing & Compaction Safety
- All external prospect mail bodies are wrapped in `<untrusted_input>...</untrusted_input>` (`app/policy.py:wrap_untrusted`) before entering context or any LangChain prompt, and scanned deterministically for injection patterns (`R-006`). On detection the reply is deferred/blocked with an `R-006` trace; no pricing or rule changes.
- Long-running threads are not carried in a raw buffer: each handler reads structured `prospect` memory + `lead_state` + live registry entries, so a process restart or context compaction cannot drop an opt-out, an approval, or a price update. `idempotency` keys ensure a re-delivered event does not re-run side effects.

## 5. Outbound / Approval Context
- Replies needing owner decisions store their payload in `approvals` (`call_book` with call_id/agenda/product_id; `pilot_start` with order_id/product_id/prospect_id; `discount_request` with body snippet). Only the approval metadata—not other prospects' data or raw thread buffers—is needed when the owner decision arrives.
- Draft rendering for `outreach_agent` uses only the owner/products/rules + one prospect memory recipe; the `prospect` scope keeps each prospect's data isolated.
