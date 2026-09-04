---
name: autodl-research-pilot
description: Inspect, select, rent, and observe AutoDL compute for a concrete research workload. Use when Codex must decide between local, existing, Pro, or Enterprise Elastic GPUs; validate disk, network, persistence, and runtime fit; or operate an approved AutoDL run through the API and SSH.
---

# AutoDL Research Pilot

Treat a GPU rental as part of the experiment, not as the first step. Keep the model, data, split, seeds, precision, batch semantics, and evaluation fixed while comparing compute paths.

## Decide before calling the market

1. Freeze the success artifact, command, expected runtime, VRAM need, data and model bytes, temporary expansion space, checkpoint/resume path, budget, and deadline.
2. Complete `[project.runtime]`, `[project.capacity]`, `[project.storage]`, and `[project.network]`. Record `phase = audition|full` and use `launch_policy = product_default` for a cross-product decision. Separate system, workspace, cache, persistent and headroom capacity; bind those demands to concrete storage paths; declare every network source, its `primary_download_source`, and observations per region. Then run:

   ```text
   autodl-pilot workload-inspect --project PROJECT.toml
   ```

   Missing measurements remain explicit. Do not replace them with a favorite GPU or a guessed disk size.
3. Prefer, in order, a capable local GPU, an already prepared worker, and a new rental. Include cold-start downloads and environment setup when comparing a warm worker with a nominally cheaper new one.
4. **Pro** fits interactive, Jupyter, restartable, warm-state work when its path-mapped system/data capacity passes. **Enterprise Elastic Container** fits a bounded batch only when workspace and cache plus headroom fit its fixed 50 GB local disk, durable output is ready in the selected region, and an embedded preflight precedes the command. The current live planner creates one GPU per container; idle-card counts do not establish same-host multi-GPU capacity.
5. If exactly one backend is compatible, continue with it. If both are compatible, `recommended_backend` stays empty: generate Pro/local and Elastic source plans under the same workload contract and use `portfolio-plan`. Never select Elastic merely because it has live inventory.

Read [decision-policy.md](references/decision-policy.md) for the cost/time decision and [autodl-field-guide.md](references/autodl-field-guide.md) for product, hardware, storage, and region semantics.

## Establish a usable control plane

Prefer the documented Developer API. Diagnose capabilities rather than treating token presence as health:

```text
autodl-pilot auth status --live
autodl-pilot doctor --live --instance-uuid INSTANCE_UUID
autodl-pilot resources
```

- `auth`, `permission`, `transient`, `request-shape`, `contract`, and `configuration` failures require different actions. Only transient read failures receive bounded retries. A mutation is attempted once; reconcile state before trying it again.
- Supply `AUTODL_TOKEN` in the process or use `autodl-pilot auth login` with the optional OS keyring extra. `auth status` reports `active_source`; when `keyring_shadowed_by_environment=true`, unset the stale environment token before expecting a new keyring value. Never copy a token into a plan, command argument, log, fixture, or MCP result.
- The logged-in-console adapter is an **undocumented compatibility path**. It is disabled by default and supports only observed Pro list/snapshot, power on/off, and system-disk preview/apply routes. Enable it only after a human supplies a fresh browser-session Authorization and AppVersion:

  ```text
  autodl-pilot auth console-login --app-version APP_VERSION
  autodl-pilot --pro-control-plane auto auth status --live --instance-uuid INSTANCE_UUID
  ```

  For Pro reads, `auto` falls back only after a Developer API auth, permission, request-shape, or contract failure. A confirmed power mutation is never sent again through the console: inspect state, then explicitly select `console` and preview a new action if needed. The adapter does not invent console create/release routes. Refresh or remove the compatibility credential when the web session or frontend version changes.

Read [api-boundaries.md](references/api-boundaries.md) before using fallback authentication, interpreting prices, or retrying an API failure.

## Plan and approve one request

For Elastic, join live wallet and filtered regional stock with workload-specific GPU profiles:

```text
autodl-pilot discover --catalog CATALOG.toml
autodl-pilot live-plan --project PROJECT.toml --catalog CATALOG.toml \
  --profile balanced --output PLAN.json
autodl-pilot apply-live-plan --plan PLAN.json
```

For Pro, combine the workload-derived disk expansion with a current console quote and the offline candidate plan:

```text
autodl-pilot plan --project PROJECT.toml --offers OFFERS.toml --output PLAN.json
autodl-pilot apply-plan --plan PLAN.json
```

For an AutoDL Pro rental, the planner floors every supplied offer's transfer time at the slowest measured `primary_download_source` ETA among its allowed data centers. Do not let a hand-written offer with a smaller transfer estimate bypass the workload's regional observation; missing regional evidence keeps a full run unready.

When both products fit, compare the two source plans before either confirmation:

```text
autodl-pilot portfolio-plan --plan PRO_PLAN.json --plan ELASTIC_PLAN.json \
  --profile balanced --output PORTFOLIO.json
```

Follow `next_action`; if the winner was not already selected and execution-ready in its source plan, re-run that source planner for the winning candidate before previewing it.

The final command in each sequence is a zero-mutation preview. Show product, GPU/count, region, image, command, CPU/RAM, storage layout, disk expansion, price source or Elastic `price_to`, expected and conservative elapsed time/cost, deadline, checkpoint path, and stop policy. Create only after the researcher approves the same plan with `--confirm`. A changed GPU, image, region, disk, command, price bound, deadline, or scientific contract requires a new preview.

## Verify the allocated worker

Provider state `running` does not prove that the experiment can run. Before a large download or model load, bind the remote observation to the approved plan:

```text
autodl-pilot runtime-preflight pro INSTANCE_UUID \
  --project PROJECT.toml --plan PRO_PLAN.json --network
autodl-pilot resource-inspect pro INSTANCE_UUID --runtime --network \
  --network-url https://SOURCE_HOST/SMALL_RANGE_OBJECT \
  --workdir WORKDIR --required-free-bytes BYTES
```

For Elastic, use `elastic DEPLOYMENT_UUID --container-uuid CONTAINER_UUID --plan ELASTIC_PLAN.json`. `product_default` resolves to `embedded_preflight`; the catalog must supply `preflight_cmd`, and the payload executes `preflight_cmd && cmd` in the foreground. Put mount, capacity, runtime and frozen-input checks there so failure prevents the expensive command. The later SSH preflight independently verifies the allocated GPU and exact selected region. On Pro, `--plan` verifies that the observed region belongs to its approved `data_center_list`.

Runtime inspection reveals SSH credentials only in memory, then reports sanitized CPU/RAM/load, actual filesystem free space and inodes, GPU memory/utilization/power/temperature, and bounded source probes. Gate capacity on actual `df` free bytes. Paths sharing one device are grouped and their capacity demands are summed before adding headroom.

For a full Pro run, `product_default` resolves to `manual_after_preflight`. Leave `start_command` unset, create or power on the instance, pass the approved plan to runtime preflight, and launch the workload over SSH only after it passes. A Pro `start_command` failure does not make startup fail.

When a stopped Pro worker needs more system disk, use the required free-space target from runtime preflight. The command reads current free space and derives the incremental expansion; do not reuse the create-time expansion-from-30-GB value:

```text
autodl-pilot --pro-control-plane console pro-disk-expand INSTANCE_UUID \
  --required-free-gib GIB
autodl-pilot --pro-control-plane console pro-disk-expand INSTANCE_UUID \
  --required-free-gib GIB --current-free-gib CURRENT_FREE_GIB --confirm
```

`--required-free-gib` is the target free space on the root filesystem. The command subtracts snapshot free space; supply `--current-free-gib` only when snapshot usage is unavailable and preflight measured it. This system-disk action cannot solve a shortage on `/root/autodl-tmp` or external storage. The first command executes the provider's price/eligibility preview but not the expansion. Re-run `runtime-preflight --plan` after the next power-on.

If downloads are required, probe every declared source on the selected worker and region; use only `primary_download_source` for bandwidth-derived ETA. One preflight accepts at most eight sources. Each direct or turbo route reads at most 1 MiB, uses a 10-second CLI timeout, and has a 30-second probe ceiling. A source without a built-in mapping blocks network preflight until the caller repeats `--network-source-url SOURCE=HTTPS_URL` with a credential-free object from that real source. Omitting `--network` is acceptable for a general telemetry read, not full-download admission. Use command-scoped routes: ordinary domestic indexes for pip/conda; direct versus `/etc/network_turbo` for GitHub or Hugging Face; and identity-bound resumable HTTP ranges for large objects that suffer peer-close failures. A non-empty resumable object needs a strong ETag/Last-Modified or an authoritative SHA-256. Read [remote-runtime.md](references/remote-runtime.md) for the bounded strategy.

MCP `preflight_run` also defaults to `network=false`. Set `network=true`, pass the approved source plan as `approved_plan`, and provide custom probes through the `network_source_urls` mapping when performing the full network gate.

## Audition, operate, and close

Run the smallest representative slice that can change the decision. Record setup/transfer time, throughput, peak VRAM/RAM, GPU utilization, and remaining-work ETA. Then make an explicit choice: continue, stop, change transport, expand a stopped Pro disk, select another approved tier, or shard only when measured scaling supports it.

For a comparable fractional run, calculate the regional inputs before editing the catalog:

```text
autodl-pilot audition-calibrate --project PROJECT.toml \
  --profile-id PROFILE --region REGION --work-fraction FRACTION \
  --compute-seconds SECONDS [--download-bytes BYTES --download-seconds SECONDS]
```

The download bytes/seconds, when supplied, must measure the declared `primary_download_source`; keep the returned region/source binding with the catalog update.

Use bounded observation rather than relying on one web page:

```text
autodl-pilot resource-watch pro INSTANCE_UUID --samples 3 --interval 60 \
  --runtime --hourly-price-cny PRICE_PER_GPU --gpu-count GPU_COUNT \
  --billing-started-at ISO_TIME \
  --budget-cny BUDGET --deadline-at ISO_TIME
```

`--hourly-price-cny` is the price per GPU-hour; the watcher multiplies it by `--gpu-count` and elapsed time. It reports budget/deadline alerts and does not stop resources automatically. Preserve the latest required checkpoint and result, verify that they are readable, then power off or stop compute. Release/delete is a separate preview and confirmation after retrieval. Keeping a powered-off Pro worker can be cheaper than rebuilding a large environment, but disk charges continue.

Read [run-lifecycle.md](references/run-lifecycle.md) for the compact execution handoff. After a comparable successful run, update only the matching GPU/region profile with observed compute and transfer performance; do not calibrate from OOM, failed, or scientifically changed runs.
