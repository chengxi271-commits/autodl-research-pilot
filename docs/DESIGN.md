# Design

## One decision core, three entry points

```mermaid
flowchart LR
    P[Project contract] --> S[Pure scheduler]
    O[Local / existing / rental offers] --> S
    B[Workload benchmark evidence] --> S
    S --> D[Explainable plan + Pareto frontier]
    D --> C[CLI]
    D --> M[MCP tools]
    D --> K[Codex Skill]
    C --> A[Official AutoDL API client]
    M --> A
    A --> G{confirm?}
    G -->|false| V[Request preview]
    G -->|true| X[AutoDL API]
```

The scheduler is a pure, offline decision layer. The API client is a control plane. SSH, artifact transfer, training commands, price verification, and timed stop enforcement are a data plane; the initial release documents that human-operated lifecycle without pretending it is an implemented runner.

## Why quotes are explicit inputs

The personal Pro API does not publish a live pre-allocation price catalog. A scheduler that claimed to price-shop the whole personal market through the official API would be misleading. Offers therefore carry provenance and observation time. Enterprise users can additionally query regional stock and constrain price through elastic-deployment fields.

## Approval scope

A preview contains the action that would be sent. Human approval covers the exact GPU, count, image, regions, startup command, modeled budget, deadline, current quote, and stop instruction in one plan. CLI/MCP default `confirm` to false but do not persist evidence of a prior preview. Pro create has no price/budget lock and v0.1 has no watchdog, so these are approval facts rather than runtime enforcement. A permanent release is intentionally outside that approval because the result-retrieval fact only exists after the run.
