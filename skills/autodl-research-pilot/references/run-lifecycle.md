# Run lifecycle

Use the shortest lifecycle that preserves the experiment and stops billing at the right time.

## 1. Admit the workload

Freeze the scientific contract and inspect runtime, capacity, storage, and network. Use `phase = audition|full`, `launch_policy = product_default`, split workspace/cache/persistent capacity, concrete paths, `primary_download_source`, and regional network observations:

```text
autodl-pilot workload-inspect --project PROJECT.toml
```

Do not rent while required fields, smoke evidence, data, environment, checkpoint/resume behavior, budget, or deadline are unresolved. Check a capable local GPU and existing warm resources before new stock.

## 2. Establish account capabilities

```text
autodl-pilot auth status --live
autodl-pilot resources
```

Use the documented Developer API by default. Refresh a rejected developer token through the human operator or optional OS keyring. Enable the undocumented console compatibility only for Pro recovery and only with a current browser session plus AppVersion; it is not an Elastic or console-create/release implementation.

## 3. Choose product and plan

- Pro: interactive, Jupyter, restartable, warm-state, or path-mapped system-disk work.
- Elastic Container: one bounded non-interactive batch whose workspace/cache plus headroom fit 50 GB and whose durable output is ready in-region.

Compare the workload-specific GPU candidates after those product gates. If both products fit, generate both source plans under the same contract and run `portfolio-plan --plan PRO_PLAN.json --plan ELASTIC_PLAN.json`; no product is the default. Include setup and primary-source regional transfer time in both elapsed time and cost. Preview the winning source plan and obtain approval before `--confirm`.

When creation succeeds, write a non-secret receipt with the correct resource kind and provider ID. Pro and Elastic live on separate control-plane surfaces, so this receipt is the stable handoff for later inspection.

## 4. Inspect the allocated worker

```text
autodl-pilot runtime-preflight KIND RESOURCE_UUID \
  --project PROJECT.toml --plan APPROVED_PLAN.json --network
```

For Elastic, add `--container-uuid`. Verify the actual filesystems for workspace, cache, and output; paths on one device are grouped before byte/inode admission. `--plan` also checks actual GPU count/model and region: Elastic must match its exact selected region, while Pro must fall inside the approved `data_center_list`. Provider status or nominal disk size does not override a failed remote preflight.

`product_default` gives Elastic an embedded gate: the catalog's `preflight_cmd` runs as `preflight_cmd && cmd`, before the large transfer or model load. On Pro it gives `manual_after_preflight`: leave `start_command` absent, create or power on, pass the approved plan to preflight, then launch through SSH. A failed Pro `start_command` does not fail instance startup.

If a stopped Pro disk must grow, preview its current expansion cost and exact GiB delta through the explicitly enabled console compatibility:

```text
autodl-pilot --pro-control-plane console pro-disk-expand INSTANCE_UUID \
  --required-free-gib REQUIRED_FREE_GIB
autodl-pilot --pro-control-plane console pro-disk-expand INSTANCE_UUID \
  --required-free-gib REQUIRED_FREE_GIB \
  --current-free-gib CURRENT_FREE_GIB --confirm
```

The target is free space on the root filesystem; the command derives the incremental expansion by subtracting snapshot free space. Supply `--current-free-gib` only when snapshot usage is unavailable and preflight measured it. This cannot expand `/root/autodl-tmp` or an external mount. The first call performs the provider preview and a local mutation preview. Apply while stopped, power on, and re-run the plan-bound filesystem preflight.

## 5. Stage and audition

Separate dependency installation, model/data transport, and scientific execution. Probe every declared source on this worker, but bind transfer ETA only to `primary_download_source`. Each route is time-bounded and receives at most 1 MiB; Hugging Face/GitHub may test direct and turbo, at most 2 MiB per source. A custom source requires a repeatable `--network-source-url SOURCE=HTTPS_URL` mapping; an absent mapping blocks network admission. Preserve completed ranges when a large response is repeatedly cut; resume only when a strong ETag/Last-Modified or authoritative SHA-256 binds the remote identity.

Before launch, resolve Python in the non-interactive shell, validate LF-only shell scripts and bundle dependencies locally, and confirm the child process receives the intended workdir/cache path.

Run a representative short slice. Update throughput, peak memory, remaining ETA, and projected total cost. Ask the researcher to continue, stop, change transport, expand, or replan only when the new evidence changes the decision.

## 6. Run and observe

- Elastic finite work stays in the foreground; command exit owns container stop.
- Pro long work uses a process owner that survives SSH disconnect and writes a named PID, log, checkpoint, and completion marker.
- `resource-inspect --runtime` supplies machine telemetry. Combine it with workload progress.
- `resource-watch` is a bounded observation window and can raise budget/deadline alerts. It never mutates the resource.

For watcher cost estimates, `--hourly-price-cny` is one GPU's hourly price and `--gpu-count` is the approved count; the estimate multiplies both by elapsed time.

Do not infer run health from a single web-console page, especially when Pro and Elastic resources appear in different product views.

## 7. Persist and stop

1. Flush the required checkpoint/result/log.
2. Verify it is readable in persistent storage or after local retrieval.
3. Preview and confirm `power-off`, `container-stop`, or `deployment-stop`.
4. Reconcile provider state after an ambiguous API response.

Elastic local state is ephemeral. Pro state remains after power-off but is not a backup and can continue incurring disk charges.

## 8. Retain or release

Decide separately after retrieval:

- retain a powered-off Pro worker when its warm environment/cache saves more than the expected disk charge;
- release Pro or delete Elastic when recovery and reuse are no longer needed.

Never interpret stop approval as release/delete approval.

## 9. Learn

Record actual price, setup/transfer/compute time, peak resources, progress rate, and bottleneck. Update only the matching GPU/region workload profile. Preserve failures as diagnostic evidence and correct the failed layer (capacity, route, package, runtime, or scientific code) before another paid attempt.
