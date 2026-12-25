# Week 3 Study & Build Guide — What We Are Building & Every Tech Used

This guide explains **everything** from today's Session 1 slides (*Persistent Agents: Checkpoints, Approvals & Exactly-Once*) and maps it directly to the code in this repo.

---

## 1. Do We Need Postgres?

**Short answer: NO.**

Look at Slide 9 (*Choosing the Backend*):

| Backend | Where data lives | Survives restart? | When to use it |
| --- | --- | --- | --- |
| `InMemorySaver` | RAM | No | Quick throwaway tests |
| **`SqliteSaver` (what we use)** | Local `.db` file | **Yes** | **Your laptop / single-server Week 3 runs** |
| `PostgresSaver` | Database server | Yes | Multi-worker production deployment |

SQLite with WAL mode (plus `durability="sync"` in LangGraph) gives us full crash recovery with **zero database server to install or pay for**.

---

## 2. What Today's Project Is (In One Sentence)

We are building **The Operator Agent** (`operator@1.0.0`): a persistent, multi-agent sales system built with **LangChain + LangGraph + FastMCP + SQLite** that sells your Week 2 **Verified Delivery Harness** over days/weeks without forgetting prospects, breaking owner rules, or sending duplicate messages after a crash.

---

## 3. Every Technology We Use & Why

| Technology | What it is | What it does in our project |
| --- | --- | --- |
| **Python 3** | Programming language | Runs the whole system |
| **FastMCP (Streamable HTTP)** | MCP server/client framework | Exposes the 5 required Sim Hours tools: `describe`, `start_session`, `deliver`, `status`, `stop` (`app/server.py`) |
| **Sim Hours Relay** | Outbound polling transport | Lets Sim Hours call your laptop behind Wi-Fi/NAT with no public URL (`app/relay.py`) |
| **LangChain** (`langchain-core`, `langchain-openai`) | LLM interface & message types | Calls the LLM (via OpenRouter/Gemini) with `<untrusted_input>` fencing (`app/graph.py`) |
| **LangGraph** (`langgraph`) | Graph framework for long-running agents | Runs steps as nodes/edges, saves **checkpoints**, pauses with **`interrupt()`**, and resumes with **`Command(resume=...)`** |
| **SQLite (WAL) / `SqliteSaver`** | Local file database | Stores run checkpoints, 3-scope long-term memory, idempotency keys, approvals, outbox, and traces (`app/store.py`) |
| **JSON Registries** | Structured config files | Single source of truth for owner, products/prices, rules, and agents (`registries/*.json`) |
| **pytest** | Test runner | Verifies all contract rules, idempotency, opt-outs, injections, and kill switch (`tests/test_operator_contract.py`) |

---

## 4. Every Key Concept from Today's Slides (Plain English)

### A. Why Processes Die (Slides 4–5)
A sales run lasts days/weeks. If your laptop sleeps or Python crashes, anything in RAM is gone. Two bugs happen:
1. **It forgets** where each prospect stands and restarts the conversation.
2. **It repeats** and sends the same email twice.

**Two Kinds of State (Quick Test: *"would another conversation need this fact?"*):**
- **Run state** → lives in a **Checkpointer** (where *one* job stands right now: drafted, waiting for approval, sent).
- **Long-term memory** → lives in a **Store** (facts shared across *all* runs: opt-outs, what a prospect said, current price).

### B. LangGraph Checkpointer, Store & Thread ID (Slides 6–9)
- **Node** = one Python step (e.g., `draft`, `policy_check`, `send`).
- **Edge** = arrow saying which node runs next.
- **State** = the shared form every node reads and updates.
- **Deterministic `thread_id`**: always compute it from the job (e.g., `prospect:acme`, `pilot:order-101`). If you use a random ID, nobody can find the checkpoint after a crash!
- **`durability="sync"`**: forces LangGraph to save the checkpoint **before** the next node starts (so a crash can't lose the last step).
- After a crash, resume with **`graph.invoke(None, config)`** — passing the original input again restarts the graph from zero.

### C. Exactly-Once = Checkpoint + Idempotency Key (Slide 12)
A checkpoint alone only guarantees **at-least-once** (if the process dies *after* sending an email but *before* saving the checkpoint, restart sends it again).
- **Fix:** Give every side effect a **fixed key** (e.g., `out-<event_id>` or `order-1001:payment`).
- When a retry arrives with the same key, the service/table skips it safely.

### D. Policy Tiers in Code — Not Just Prompts (Slides 13–15)
- **AdhereBench (Dec 2026):** Coding agents only follow **38%–53%** of rules written purely in prompts.
- **Fix:** Put ONE code executor (`PolicyGate` in `app/policy.py`) in front of **every** action. It assigns one of 4 tiers **before** running:
  1. **`act`** — safe, runs immediately (e.g., draft reply, enrich CRM).
  2. **`act_and_tell`** — runs, then notifies owner (e.g., standard template using registry price).
  3. **`wait_for_owner`** — pauses until owner decides (e.g., discounts, custom prices, paid pilots, calls).
  4. **`never`** — blocked hard, **no approval can unlock it** (e.g., opted-out prospect, prompt injection, kill switch on).

### E. Waiting for the Owner: `interrupt()` & The "Runs Twice" Trap (Slides 16–19)
- **`interrupt({...})`** saves state to SQLite and stops the run. No process has to stay alive!
- Hours or days later, resume on the same `thread_id` with **`Command(resume="approve" | "refuse")`**.
- **THE TRAP (Slide 17):** LangGraph saves *between nodes*, not between lines. On resume, the node restarts from line 1 — so anything *before* `interrupt()` runs **twice**!
  - **Fix 1:** Put `interrupt()` alone in its own node (put side effects like `notify_owner` in a separate node before it).
  - **Fix 2:** Give any pre-interrupt side effect a fixed idempotency key.
- **Approvals Queue (Slide 18):** Every paused item must show **What** (exact draft/action), **Why it stopped** (tier + rule ID), and **What happens next** (if yes / if no) — never a bare *"Approve?"*.

---

## 5. How Every Slide Maps to Our Code in This Folder

| Slide Topic | Where it lives in `/Users/apple/Downloads/Tenx/week3/` |
| --- | --- |
| Front door (`operator@1.0.0`, 5 tools) | `app/server.py` |
| Behind-NAT Sim Hours connection | `app/relay.py` |
| Calling the live world (`world.mcp_url`) | `app/world_client.py` |
| Single source of truth (prices, rules, agents) | `registries/owner.json`, `products.json`, `rules.json`, `agents.json` + `app/registries.py` |
| Context recipes + `<untrusted_input>` fence | `app/context.py` |
| Long-term memory + idempotency + traces + outbox | `app/store.py` (SQLite WAL) |
| 4-tier code-enforced Policy Gate | `app/policy.py` |
| LangChain + LangGraph orchestration | `app/graph.py` + `app/agents.py` |
| Automated contract & safety tests | `tests/test_operator_contract.py` |

---

## 6. Quick Start & Next Upgrade

1. **Test what we have right now:**
   ```bash
   python3 -m venv .venv && source .venv/bin/activate
   pip install -r requirements.txt
   pytest -v
   ```
2. **Next code upgrades to match Session 1 slides 100%:**
   - Upgrade `app/graph.py` to attach **`SqliteSaver`** (`durability="sync"`), deterministic `thread_id` (`prospect:<id>` / `pilot:<id>`), and a **dedicated `approval` node** using **`interrupt()` / `Command(resume=...)`**.
   - Run the two hands-on proofs:
     1. Kill the process mid-draft → restart → verify it resumes without re-drafting or double-sending.
     2. Ask for a 15% discount → process pauses → refuse in a new process → verify reply sends **without** the discount.
