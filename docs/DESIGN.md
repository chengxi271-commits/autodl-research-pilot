# Design

## API-first without putting HTTP in the scheduler

```mermaid
flowchart LR
    P[Research contract] --> L[Live planner]
    C[Elastic catalog<br/>performance + ceilings] --> L
    A[Official AutoDL API] -->|wallet, deployments,<br/>images, filtered stock| L
    L --> O[GpuOffer values]
    O --> S[Pure scheduler]
    S --> D[Decision + Pareto frontier]
    D --> E[Exact Elastic payload]
    E --> H{human confirms?}
    H -->|no| V[Local preview]
    H -->|yes| R[Refresh wallet,<br/>stock, deadline]
    R --> X[Create deployment API]
```

The live planner is an adapter, not a second scheduler. It converts current API observations and a small supported-GPU catalog into the same `GpuOffer` values used by the offline planner. Cost/time selection remains deterministic and testable without network access.

The separation keeps each source honest:

- AutoDL API supplies current account and availability state.
- The catalog supplies workload evidence and the operator's accepted price ceiling.
- The scheduler supplies feasibility, conservative estimates, Pareto alternatives, and profile choice.
- The Elastic payload makes the selected ceiling and resource constraints executable.

## Enterprise Elastic path

`discover_live_context` reads wallet and one stock response for each profile/region pair. It also reads every page of Elastic deployments and private images when the token has those permissions, recording a structured access result when it does not. Stock requests include GPU, CUDA, CPU, container-memory, region, and price filters. Responses are redacted before they can enter a plan or MCP result.

`plan_live` treats documented cash plus voucher balance as a live upper bound on the project budget. A stock result does not become a price quote: the profile's `price_ceiling_cny` is used as the conservative hourly cost and encoded as `container_template.price_to`.

The v0.2 live path creates a one-GPU `Container`. This is deliberate product scope. AutoDL's stock API checks single-card availability, and multiple idle cards need not share a host. A later multi-GPU path should add same-host evidence and measured scaling rather than loosen the current interpretation.

`apply_live_plan(confirm=false)` is entirely local. With confirmation it checks the selected GPU/count/ceiling against the payload, verifies that no active deployment already uses the frozen run name, rechecks private-image access and presence when selected, and refreshes every catalog stock filter. A change in profile-level availability returns to planning instead of creating from a stale ranking. The deployment endpoint is called only after those reads, the wallet bound, and the frozen deadline still support the plan.

## Personal Pro path

Pro account reads and lifecycle calls use the same API client, while pre-allocation planning remains quote-driven. The published Pro API has no market stock or price catalog and no create-time price ceiling. Pro snapshot price fields are preserved raw because their current endpoint documentation does not declare a unit.

## Control plane and data plane

The API client is the control plane: discovery, allocation, state, stop, and deletion. SSH, data staging, the workload smoke test, foreground training, logs, metrics, checkpoints, and result retrieval are the data plane. The Codex Skill coordinates both, but API status alone is never treated as evidence that a scientific run is healthy or complete.

## Approval scope

A preview shows the exact product, GPU/count, regions, image, command, CPU/RAM range, price ceiling, expected/conservative time and cost, wallet observation, deadline, and stop behavior. Confirmation applies to that request. Changing one of those facts means regenerating the plan; changing an idle-card count without changing availability does not.

Permanent release or deployment deletion is separate from creation approval because result retrieval is only knowable after the run.
