# AutoDL API implementation boundary

The canonical concise boundary is maintained in [`skills/autodl-research-pilot/references/api-boundaries.md`](../skills/autodl-research-pilot/references/api-boundaries.md). This document records the resulting product contract.

| Capability | Personal Pro API | Enterprise elastic API | Planner behavior |
|---|---:|---:|---|
| Wallet balance | Yes | Yes | Read before an approved paid action |
| Create/start/stop/release | Yes | Deployment lifecycle | Preview first; explicit confirmation |
| Existing-instance actual price | After allocation | After allocation | Mark as post-allocation evidence |
| General live price catalog | No public endpoint | Price filters, not per-machine quote | Accept a current configured quote |
| Regional GPU stock | No public Pro endpoint | Yes | Treat as single-card inventory |
| Enforced account budget/price lock | No public endpoint | Product-specific max-price fields | Approval ceiling only; v0.1 has no watchdog |
| Package/day/week/month purchase | Web console | Product-specific | Human action; do not invent an API |

The project intentionally does not use private browser Cookie/XSRF endpoints for ordinary market machines. They are outside the published developer contract and would make a billing tool depend on an unstable logged-in web session.

Pro API use requires personal real-name or enterprise verification; elastic deployment requires enterprise verification. Pro create accepts 1–4 GPUs and 0–500 GB system-disk expansion. Wallet and snapshot price integers are milli-CNY, so adapters expose added `*_cny` values. Personal Pro quotes are not locked: after create, read snapshot and compare actual `payg_price_cny`; v0.1 leaves any mismatch power-off to the human/Codex operator.
