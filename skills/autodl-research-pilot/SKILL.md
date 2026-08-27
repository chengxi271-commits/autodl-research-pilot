---
name: autodl-research-pilot
description: Plan and operate AutoDL research compute from the official API. Discover live enterprise stock and wallet state, choose a GPU from workload evidence and a price ceiling, preview the exact deployment, wait for human approval, then create, monitor, stop, and retrieve the run.
---

# AutoDL Research Pilot

Use this skill when a research task may need AutoDL compute. Start from the API and the experiment contract, not from a favorite GPU model. Keep model, dataset, split, seeds, precision semantics, batch semantics, and evaluation fixed while comparing hardware.

## Choose the product path first

- **Enterprise Elastic** is the API-first path. Discovery reads wallet and filtered regional stock, then includes deployments and private images when the token exposes them. Container and event reads apply after a deployment UUID exists. A selected plan becomes an Elastic `Container` deployment with an API-enforced `price_to` ceiling.
- **Personal Pro** exposes wallet, existing instances, snapshots, status, images, and lifecycle actions, but no public pre-allocation price or stock catalog. Ask for a fresh console quote before creating a new Pro instance. Do not present configured Pro quotes as API-discovered prices.

Read [api-boundaries.md](references/api-boundaries.md) before interpreting an endpoint. Read [autodl-field-guide.md](references/autodl-field-guide.md) when choosing GPU/CPU/RAM, storage, images, commands, monitoring, or recovery.

## Plan from live state

1. Freeze the workload: completion condition, reference runtime or throughput, minimum VRAM, precision, useful GPU count, scaling evidence, data location, output path, checkpoint interval/resume command, budget, and exact deadline.
2. Run the cheapest representative smoke test that can catch a real import, data-path, CUDA, or OOM failure. Skip calibration when it cannot change the hardware choice.
3. For Enterprise Elastic, define supported GPU profiles with workload throughput evidence, VRAM, setup/transfer time, CPU/RAM bounds, regions, and a maximum hourly price. Call `live-plan`; it reads wallet and filtered stock itself. For Personal Pro, read account state and combine it with a current console quote through `plan`.
   If `dc_list` contains several regions, make the input and output paths available in every one of them or restrict the list to the prepared region. `/root/autodl-fs` is a same-region mount and must be initialized there first.
4. Reject candidates that miss VRAM, CUDA/framework compatibility, inventory, conservative budget, or conservative deadline. AutoDL's generic benchmark is a prior only: it is single-GPU, uses synthetic in-memory data, and excludes the workload's CPU and I/O path.
5. Show the chosen candidate and Pareto alternatives with expected/conservative total time and cost. Explain when a faster expensive GPU wins because its shorter runtime reduces the whole bill.

Enterprise main path:

```text
autodl-pilot discover --catalog CATALOG.toml
autodl-pilot live-plan --project PROJECT.toml --catalog CATALOG.toml --profile balanced --output PLAN.json
autodl-pilot apply-live-plan --plan PLAN.json
```

`live-plan` performs discovery even when `discover` was not run separately. The last command is a zero-mutation preview. Show its exact allowed regions, GPU, count, image, command, CPU/RAM bounds, `price_to`, expected/conservative cost, wallet observation, deadline, and stop behavior.

## Approval and execution

- Wallet, stock, image, instance, deployment, container, status, and snapshot reads need no spending confirmation.
- Create, start, stop, delete, power-off, and release default to previews. Execute after the human approves the displayed action by requesting the same operation with `confirm=true` or `--confirm`.
- Before confirmed Elastic creation, re-read wallet, the frozen run name, the selected image when private, and every catalog stock filter; then recheck deadline feasibility. If the selected profile disappears or a previously unavailable candidate appears, return to planning rather than creating from a stale ranking or silently substituting an unapproved GPU or a region outside the approved `dc_list`.
- A change to GPU/count, image, command, price ceiling, budget, deadline, or scientific contract needs a new plan. A normal fluctuation in idle-card count does not.
- Keep the developer token in `AUTODL_TOKEN`; never place it in a command argument, plan, log, repository file, or MCP response.

```text
autodl-pilot apply-live-plan --plan PLAN.json --confirm
autodl-pilot api deployments
autodl-pilot api containers --payload '{"deployment_uuid":"DEPLOYMENT_UUID","page_index":1,"page_size":10}'
autodl-pilot api events --payload '{"deployment_uuid":"DEPLOYMENT_UUID","page_index":1,"page_size":10,"offset":0}'
autodl-pilot deployment-stop DEPLOYMENT_UUID
autodl-pilot deployment-stop DEPLOYMENT_UUID --confirm
autodl-pilot deployment-delete DEPLOYMENT_UUID
autodl-pilot deployment-delete DEPLOYMENT_UUID --confirm
```

## Operate the research run

### Enterprise Elastic

- The current planner creates one bounded `Container` run. AutoDL also exposes `Job` for independent finite tasks and `ReplicaSet` for services; those deployment types are documented context, not generated by v0.2.
- Run training in the foreground. `python train.py &` makes the command finish while work is still running and breaks the container lifecycle. Put complex setup in a script and call the environment's Python by absolute path when a non-interactive shell would not initialize Conda.
- Container-local data is not persistent after stop, and the stopped container cannot be restarted. Without reuse it is released immediately; a reuse cache may retain leftovers but is not guaranteed storage. Copy hot input from `/root/autodl-fs` to `/root/autodl-tmp`, and write checkpoints/results back to persistent storage before the command exits. The five-second `cmd_before_shutdown` hook is not a checkpoint-upload window.
- With `reuse_container=true`, a cached stopped container can retain files from its previous run. Make the command create or clean a run-specific working directory before staging data; reuse cache only when those leftovers are intentional.

### Personal Pro

- For a long SSH run, use `screen`, `tmux`, or a Jupyter terminal and redirect stdout/stderr to a named log. A disconnected SSH/IDE session must not own the training process.
- API power-on supports GPU mode only. Web-console no-card mode can be useful for low-cost debugging or transfer, but do not claim the API selected it.
- After create or power-on, read the snapshot and verify the current price in the console before committing to a long run. The documented Pro snapshot exposes raw `payg_price` fields without declaring their unit, and Pro creation has no public max-price field.

### Both modes

- Start diagnosis with `nvidia-smi -l 1` and CPU/RAM observation. GPU at 0% means first check device use and CUDA/framework compatibility. Stable 90%+ utilization supports considering a faster GPU or measured multi-GPU scaling. Low or oscillating utilization points first to CPU, DataLoader, storage, or synchronization.
- A RAM-limit kill differs from CUDA OOM. For CUDA OOM, first check stale GPU processes and whether batch size 1 fits before changing the experiment or renting more hardware.
- Prefer single-host multi-GPU after a measured scaling test. Elastic stock is single-card inventory; several idle cards can be on different hosts. Independent trials may use separate containers, but that is not synchronous distributed training.
- Persist logs and checkpoints, verify the expected result is readable, then stop GPU billing. Release/delete is a separate decision after retrieval. Powered-off Pro data is retained, but a continuously stopped instance may be released after 15 days; local disks are not a backup.

## Learn from the finished run

After retrieval, record the container's documented `price / 1000` CNY rate, setup and transfer time, same-workload compute time or throughput, peak GPU/host memory, and the observed GPU/CPU/I/O bottleneck. Update only the matching catalog profile: with a fixed reference run, set `performance_factor = reference_compute_time / observed_compute_time`, and raise confidence only after comparable repeated runs. Keep failed, OOM, changed-precision, changed-data, and heavily input-bound runs as diagnosis notes rather than throughput calibration. This feedback loop is what improves the next rental decision.

Use [run-lifecycle.md](references/run-lifecycle.md) for the compact handoff and [decision-policy.md](references/decision-policy.md) for scheduler math.
