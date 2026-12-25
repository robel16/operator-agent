# Evidence — Week 2 Delivery Harness Docs

This folder contains **verbatim copies** of four documents from the Week 2 Verified Delivery Harness repository (`robel16/delivery-harness`) so that claims in `OFFER.md`, `CLAIMS.md`, and `README.md` can be checked inside this submission:

- `week2-delivery-harness/README.md`
- `week2-delivery-harness/DESIGN.md`
- `week2-delivery-harness/CLAIMS.md`
- `week2-delivery-harness/RESULTS.md`

Why they are here: `registries/products.json` lists these as `evidence_refs`, and the Week 3 agent quotes evidence paths only from the registry. They were copied unchanged from `/Users/apple/Downloads/Tenx/week2/delivery-harness` on 2026-12-25.

Limitations (also disclosed in `CLAIMS.md` gap 11 and gap 5):
- Links inside these documents resolve inside the Week 2 repository, not this one; their content is unchanged.
- The Week 3 local sales-week run does **not** execute the Week 2 harness or call a live `factory@1.0.0` endpoint. It records pilot orders in local work memory and simulated observations. The Week 2 tests/claims referenced inside these files were not re-run from this folder.
