---
name: autodl-research-pilot
description: Decide whether a research workload should use a local, existing, or newly rented AutoDL GPU, compare total cost and completion time, and operate only a human-approved AutoDL plan through preview-first API tools.
---

# AutoDL Research Pilot

Use this skill for research-compute admission, GPU selection, and approved AutoDL instance lifecycle actions. Keep the scientific contract and the infrastructure plan separate: changing a model, dataset, seed set, precision, batch semantics, or evaluation protocol is a research decision, not a scheduling optimization.

## Decide before renting

1. Capture the workload, budget, deadline, minimum VRAM, parallelism, setup/transfer time, and expected work on a baseline GPU.
2. Require the concrete admission facts that prevent paying to discover an import, path, or configuration error: scientific go/no-go decided, local smoke passed, data ready, environment identified, and a checkpoint path for long runs.
3. Compare local hardware, already-paid/running instances, and rental quotes in one plan. Use measured same-workload throughput first; label historical or estimated throughput as lower confidence.
4. Read [decision-policy.md](references/decision-policy.md) when choosing or explaining a policy. Read [api-boundaries.md](references/api-boundaries.md) before relying on live price, stock, or a new endpoint.
5. Report the selected action, Pareto alternatives, expected and conservative completion time/cost, quote provenance, assumptions, and every rejected hard constraint. Say `do not rent yet` when an admission gate fails.

Use this compact intake when the user starts from natural language:

```text
workload/stage; baseline GPU + measured hours; minimum VRAM; usable GPU count/scaling;
budget; exact deadline with timezone; local/existing resources; candidate hourly quotes + checked time;
setup/transfer hours; scientific/smoke/data/environment/checkpoint readiness;
image UUID; CUDA code; disk; regions; start command or manual launch; human stop instruction.
```

Resolve phrases such as “明晚” to one exact timestamp with the user before planning. `deadline_at` freezes `planned_at` and the scheduler uses the stricter of its remaining duration and `deadline_hours`.

Do not infer a real-time personal-account price catalog from the Pro API. Use a current human-supplied quote or measured existing-instance price. Enterprise GPU stock is single-card inventory and does not prove same-host multi-GPU capacity.

## Human approval

- Balance, instance, status, snapshot, image, stock, and plan queries are read-only and may run without a spending confirmation.
- A create/start/stop/release tool with `confirm=false` is a no-network mutation preview. Show the exact GPU, count, region, image, command, expected/conservative modeled cost, deadline, quote source, and human stop instruction. In v0.1, bare power-on remains preview-only because an existing instance cannot yet be rebound to a current-price run plan.
- After the user approves that bounded plan, call the same action with `confirm=true`. Re-approval is needed only when GPU, count, image, command, budget ceiling, deadline, or scientific contract changes.
- Only a quote explicitly marked current may be confirmed; illustrative fixtures are planning-only. An override may fill missing deployment fields but must not change frozen plan values.
- Version 0.1 does not enforce budget/deadline/stop policy at runtime and Pro create has no max-price lock. Immediately read snapshot after creation and compare `payg_price_cny` with the approved quote; the human/Codex operator must issue power-off on mismatch, completion, failure, or deadline.
- Release remains a separate action after expected results are locally readable; when unsure, power off and preserve the instance.

Read [run-lifecycle.md](references/run-lifecycle.md) when the task includes staging, launching, monitoring, result retrieval, or release.

## Tools

Prefer MCP tools when available. Otherwise use the equivalent CLI:

```text
autodl-pilot plan --project PROJECT.toml --offers OFFERS.toml --profile balanced
autodl-pilot api wallet
autodl-pilot api instances
autodl-pilot api images
autodl-pilot apply-plan --plan PLAN.json
autodl-pilot apply-plan --plan PLAN.json --confirm
```

Never pass the AutoDL developer token on the command line. Use `AUTODL_TOKEN` in the process environment.
