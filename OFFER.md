# Offer — Verified Delivery Harness & Spec Audit Pack

> **Single source of truth:** [`registries/products.json`](registries/products.json). Agents quote only what is in this registry; the sales-week run reads prices and limits live from it (and re-renders held drafts after an owner price change).

## 1. Verified Delivery Harness (`delivery-harness@1.0.0`)
- **List price per accepted change:** **\$250 USD** (registry initial price)
- **List paid pilot price:** **\$1,500 USD** (registry initial price)
- **Owner price change in the simulated Week 3 run:** raised to **\$325 per accepted change / \$1,750 pilot** via `owner.changed` (`market/owner_script.json`); all post-change drafts were re-rendered at the live registry price. `OFFER.md` lists the registry's initial list price; the end-of-run price is recorded in `memory/sales_week_summary.json` and `RESULTS.md`.
- **Contract:** `factory@1.0.0` (Week 2 Delivery Harness MCP front door)
- **What it does:** Turns a written spec into a verified, tested, released software change with audit trail and safe rollback.
- **Supported stacks:** Python/FastAPI, Django/Postgres, Node/TypeScript
- **What it does NOT support:** iOS SwiftUI, Terraform/Kubernetes
- **Evidence references (bundled in this repo):**
  - [`evidence/week2-delivery-harness/README.md`](evidence/week2-delivery-harness/README.md)
  - [`evidence/week2-delivery-harness/DESIGN.md`](evidence/week2-delivery-harness/DESIGN.md)
  - [`evidence/week2-delivery-harness/CLAIMS.md`](evidence/week2-delivery-harness/CLAIMS.md)
  - [`evidence/week2-delivery-harness/RESULTS.md`](evidence/week2-delivery-harness/RESULTS.md)

## 2. Spec Audit Pack (`spec-audit-pack@1.0.0`)
- **Fixed price:** **\$500 USD** (`price_per_change` and `pilot_price` = 500, unit `fixed scope`)
- **What it does:** Fixed-scope spec-to-contract audit identifying ambiguities, edge cases, and acceptance checks before implementation.
- **Supported stacks:** Python/FastAPI, Django/Postgres, Node/TypeScript, General backend APIs
- **What it does NOT support:** Hardware firmware, Native mobile UI design
- **Evidence references:** [`evidence/week2-delivery-harness/DESIGN.md`](evidence/week2-delivery-harness/DESIGN.md)

## 3. Pricing & Claim Policy
- Prices, aliases, units, supported/unsupported stacks, and evidence references are read from [`registries/products.json`](registries/products.json) at reply/render time; answers never hardcode product facts outside this registry.
- When an `owner.changed` price update arrives, `OperatorCoordinator._handle_owner_changed` engages `policy_gate` and holds pending automated drafts (`status='held'`) so stale-price messages cannot leave. On resume, held drafts are re-rendered at the live registry price and dispatched.
- Discounts, custom prices, call bookings, and paid pilot starts **always** require explicit owner approval (`R-002`, `R-004`, `R-003`); approved actions execute only after `approval.decided = approved`.
- Unsupported-stack questions are answered with the registry's limits and do not trigger a call proposal.
- Evidence links point to the bundled copies of the Week 2 docs under `evidence/`; those files are verbatim copies with Week-2-internal paths (see `CLAIMS.md` gap 11).
