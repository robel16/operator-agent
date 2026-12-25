# The Operator Agent (TRP2 Week 3 — `operator@1.0.0`)

A persistent, registry-driven, multi-agent sales operator that sells the Week 2 **Verified Delivery Harness** (`delivery-harness`) and a secondary **Spec Audit Pack** (`spec-audit-pack`) into a simulated B2B market. It runs inside strict, code-enforced rules: no contact after opt-out, no unapproved discounts, no stale prices after an owner price change, and calls/paid pilots only execute after owner approval.

> **Simulation-only:** all 32 prospects in `market/prospects.json` are synthetic. No real people, inboxes, payments, or external networks are contacted by the local run. Everything runs in local SQLite + JSON files.

## Quick start

```bash
# from /Users/apple/Downloads/Tenx/week3 (Python 3.12)
source .venv/bin/activate
pip install -r requirements.txt          # only needed on a fresh checkout

pytest -q                                # 17 contract/memory tests
python evals/run_evals.py                # 12 cases, pass^3 -> evals/results.json
python scripts/run_sales_week.py         # 4-week simulated cycle -> memory/*.json + traces/sales_week.jsonl
python scripts/generate_reports.py       # regenerates RESULTS.md, CLAIMS.md, FAILURES.md, AUTONOMY.md from generated files
```

`python scripts/run_sales_week.py` prints the complete summary JSON; the same content is written to `memory/sales_week_summary.json`.

## What is implemented

| Area | Where | What it does |
| --- | --- | --- |
| Contract front door | `app/server.py` | FastMCP Streamable HTTP server exposing the 5 `operator@1.0.0` tools: `describe`, `start_session`, `deliver`, `status`, `stop` (idempotent on ids). |
| Agents & orchestration | `app/graph.py`, `app/agents.py` | `lead_agent` + 4 specialists (`research_agent`, `outreach_agent`, `conversation_agent`, `pilot_delivery_agent`) routed through a LangGraph `StateGraph`. |
| Registries | `registries/*.json` + `registries/schemas/` | Schema-validated owner, products (2), rules (14 numbered: `R-001`–`R-014`), and agents (5) — adding data does not require new code for products/rules/agents. |
| Context recipes | `app/context.py`, `CONTEXT.md` | Per-agent bounded context; only the allowed registries/memory scopes enter a step; external mail is wrapped in `<untrusted_input>`. |
| Persistent memory | `app/store.py`, `memory/` | SQLite WAL store + 3 memory scopes (`prospect`, `work`, `business`) with `source`, `timestamp`, `replaced_by`, `forgotten`; weekly exports `memory/week1.json`–`week4.json`. |
| Policy gate | `app/policy.py`, `RULES.md`, `AUTONOMY.md` | 4 code-enforced tiers (`act`, `act_and_tell`, `wait_for_owner`, `never`), producer-identity gate (`R-008`), injection fence (`R-006`), opt-out protection (`R-001`), kill switch (`R-007`). |
| Approvals | `app/agents.py`, `approvals` table | Discounts (`R-002`), call bookings (`R-004`), and paid pilot starts (`R-003`) queue for owner decision; only `approval.decided = approved` executes the action. |
| Outbox & exactly-once | `app/store.py`, `app/agents.py` | Drafts are queued, held on an owner price change, re-rendered from the live registry on resume, then dispatched with an atomic `pending → sent` update on deterministic `msg_id`s. |
| Evidence & evals | `evidence/`, `evals/`, `traces/`, `RESULTS.md`, `CLAIMS.md`, `FAILURES.md` | Verbatim Week 2 harness docs, 12 `pass^3` evals, 171 JSONL traces, and generated reports tied to real artifact values. |

## Framework, models, and deterministic mode

- **Stack:** Python 3.12, FastMCP, LangChain (`langchain-core`, `langchain-openai`), LangGraph + `langgraph-checkpoint-sqlite`, SQLite (WAL), JSON Schema (`jsonschema`), pytest.
- **Default model in traces when no live LLM key is configured:** `deterministic-policy-v1` with recorded cost `$0.00`. `app/graph.py:build_llm()` returns the `ChatOpenAI` client only for a plausibly real key (not a short placeholder); otherwise every reply uses the registry-backed deterministic path.
- **With a real key configured** (`OPENAI_API_KEY`, optional `OPENAI_BASE_URL`, `OPERATOR_MODEL`): normal Q&A replies are drafted via LangChain using only product-registry facts + `<untrusted_input>` fencing, then checked against a registry-fact guard; failures fall back to the deterministic answer. **This live-LLM path is wired but was not exercised in this run** — see `CLAIMS.md` gap 1.
- The local `.env` contains a placeholder key (1 character), intentionally treated as unconfigured to avoid 401 noise.

## Server / relay (optional)

```bash
python app/server.py          # FastMCP Streamable HTTP on HOST:PORT, path /mcp
python app/relay.py           # outbound relay poller (requires SIMHOURS_RELAY_KEY)
```

These entrypoints exist and are not exercised by the local sales-week run; see `CLAIMS.md` gap 3.

**Debug incoming Sim Hours payloads:** the relay prints every inbound message payload (`<- tool (message_id=...) payload={...}`) and appends both inbound and outbound records as JSONL to `traces/simhours_inbound.jsonl` (override with `SIMHOURS_INBOUND_LOG=/path/file.jsonl`). That file is gitignored because payloads may contain sandbox tokens. Inspect the latest exchange with:

```bash
tail -n 2 traces/simhours_inbound.jsonl | python -m json.tool --json-lines
```

## Documents & artifacts

- `OFFER.md` — product offer, prices, support limits, and Week 2 evidence links.
- `RULES.md` — all 14 numbered rules with owner/scope/tier/enforcement.
- `ARCHITECTURE.md` — agents, registry layout, persistence, policy/approval/outbox flow, LLM integration.
- `CONTEXT.md` — per-agent context recipes, single source of truth, 3-scope memory, injection fencing.
- `AUTONOMY.md` — 4 policy tiers backed by trace IDs from the actual run.
- `FAILURES.md` — interim scenarios → code defenses → before/after `pass^3` eval results.
- `RESULTS.md` — forecast vs actual, per-prospect final states, delivery/approval/control metrics, cost, evals.
- `CLAIMS.md` — verified claims with exact backing files/trace IDs, plus all known gaps and a note to the owner.
- `registries/`, `market/`, `memory/`, `traces/`, `evals/`, `evidence/`, `scripts/`, `tests/`, `interim/`.

## Credits

Built for TRP2 Week 3 on top of the Week 2 **Verified Delivery Harness** (`app/` artifacts vendored under `evidence/week2-delivery-harness/` for claim traceability; source repository: `robel16/delivery-harness`). Course material: *TRP2 Week 3 — The Operator Agent* (`doc/TRP2 Week 3.pdf`).
