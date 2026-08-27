# AutoDL API implementation boundary

The canonical concise boundary is maintained in [`skills/autodl-research-pilot/references/api-boundaries.md`](../skills/autodl-research-pilot/references/api-boundaries.md). This document records the resulting product contract.

| Capability | Personal Pro API | Enterprise elastic API | Planner behavior |
|---|---:|---:|---|
| Wallet balance | Yes | Yes | Read before an approved paid action |
| Create/start/stop/release | Yes | Deployment lifecycle | Preview first; explicit confirmation |
| Existing-instance price fields | Raw fields after allocation | Container price after allocation | Convert only units documented by that endpoint |
| General live price catalog | No public endpoint | Price filters, not a precise quote | Pro uses a console quote; Elastic models `price_to` |
| Regional GPU stock | No public Pro endpoint | Yes | Treat as single-card inventory |
| Hourly allocation-price bound / total-spend cap | No public endpoint | `price_to` bounds the schedulable base hourly price; no total-spend cap | Wallet bounds planning; no runtime budget watchdog |
| Package/day/week/month purchase | Web console | Product-specific | Human action; do not invent an API |

The client uses published developer endpoints rather than logged-in browser internals.

Pro API use requires personal real-name or enterprise verification; elastic deployment requires enterprise verification. Pro create accepts 1–4 GPUs and 0–500 GB of **system-disk** expansion. The current Pro snapshot documentation does not declare a unit for `payg_price` or `origin_pay_price`, so the client preserves them raw. Personal Pro quotes are not locked: after create, inspect the snapshot and verify the allocated price in the console before a long run.

The Enterprise v0.2 path implements private-image, deployment-list, container-list, container-event, stock, create, stop, and delete operations. Stock is queried with the same `price_to`, region, CUDA, CPU, RAM, and GPU filters used for deployment. Its idle count proves availability under those filters, not an exact allocated price or same-host multi-GPU capacity.
