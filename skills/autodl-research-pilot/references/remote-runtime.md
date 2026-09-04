# Remote runtime handoff

Use this reference after an allocation exists or when network/storage evidence is needed before a full run. The inspection API is intentionally agentless and bounded; it does not expose arbitrary remote execution.

## One-shot preflight

Pro:

```text
autodl-pilot runtime-preflight pro INSTANCE_UUID \
  --project PROJECT.toml --plan PRO_PLAN.json --network
```

Elastic:

```text
autodl-pilot runtime-preflight elastic DEPLOYMENT_UUID \
  --container-uuid CONTAINER_UUID --project PROJECT.toml \
  --plan ELASTIC_PLAN.json --network
```

The command combines `workload-inspect` with one remote observation. Interpret it in this order:

1. `workload.complete` must be true.
2. The approved plan must match actual GPU count/model and region. Elastic must equal its exact selected region; Pro must be inside the approved `data_center_list`.
3. Workspace, cache, and persistent-output paths must resolve to the intended mounts. Paths sharing a device are grouped, their byte/inode demands are summed, and headroom is added once per group.
4. Actual free bytes/inodes must meet those grouped requirements. Do not substitute a provider-reported nominal total.
5. Confirm host RAM and available working set, Python/runtime, and CUDA/framework compatibility before model load.
6. When network is material, inspect every declared source but bind ETA only to `primary_download_source` on this region. A short probe is not a multi-gigabyte throughput guarantee.

The connection snapshot is requested with `reveal_secrets=True` only inside `remote.py`. The password is passed directly to the SSH session and excluded from `repr`, public JSON, run receipts, and errors.

For an existing stopped Pro worker whose actual requirement exceeds its current disk, pass the target free space from preflight. The command subtracts current free space to derive the incremental expansion; the create-time expansion relative to a 30 GB baseline is a different value:

```text
autodl-pilot --pro-control-plane console pro-disk-expand INSTANCE_UUID \
  --required-free-gib REQUIRED_FREE_GIB
autodl-pilot --pro-control-plane console pro-disk-expand INSTANCE_UUID \
  --required-free-gib REQUIRED_FREE_GIB \
  --current-free-gib CURRENT_FREE_GIB --confirm
```

`--required-free-gib` is the desired free space on `/`, not an expansion increment. Current free space comes from the snapshot; pass `--current-free-gib` only when that field is unavailable and preflight supplied the measurement. The command cannot grow `/root/autodl-tmp` or external storage. The provider price/eligibility preview is read on both paths; only the second applies the expansion. Power on and repeat `runtime-preflight --plan` before staging.

## Transport audition

Use one representative object from every large source on the actual worker and region. Compare only modes available for that source:

```text
direct
direct with command-scoped /etc/network_turbo
an identity-compatible mirror
same-region file storage or OSS
local-to-worker staging
```

Runtime preflight uses a bounded range probe for every declared source, up to eight sources per call. Each direct or turbo route requests at most 1 MiB, uses a 10-second CLI timeout, and has a 30-second probe ceiling; Hugging Face and GitHub may test both routes, at most 2 MiB per source. A custom/private source needs a credential-free object from that origin:

```text
autodl-pilot runtime-preflight KIND RESOURCE_UUID \
  --project PROJECT.toml --plan PLAN.json --network \
  --network-source-url private_oss=https://HOST/PATH/probe.bin
```

Repeat `--network-source-url` for multiple custom sources. A missing source mapping blocks network preflight; omit `--network` only for a general telemetry/capacity observation. Record response class, bytes, seconds, and selected route. Route-unreachable, access-denied, peer-close, and slow-but-progressing results require different actions.

For a large HTTP object with a stable identity:

```text
autodl-resumable-http URL OUTPUT \
  --chunk-size-mib 32 --workers 4 --retries 3 --timeout 30
```

Before reusing chunks, the downloader binds the sanitized URL and object length to a strong ETag or Last-Modified; when neither exists, an authoritative `--sha256 EXPECTED_SHA256` is required. The binding is stored as `.parts/object-identity.json`, range requests carry `If-Range`, and an identity change refuses the old chunks. URL queries and credentials are omitted from JSON and the binding. Increase workers only after a short test shows higher aggregate throughput without excessive failure. If long ranges repeatedly terminate after partial progress, reduce chunk size before increasing the total wall allowance.

For Hugging Face, bind the exact revision and required file list before downloading. Disable Xet only when the selected route is incompatible with it. A mirror or ModelScope copy is usable only when its selected bytes can be tied to the same model identity; availability for one model says nothing about another.

Install pip/conda dependencies in a separate phase with network-turbo variables unset unless the package-index probe says otherwise. A successful wheel install does not admit the weight-transfer route.

## Launch closure

Before the paid long phase:

- resolve an executable Python path in the actual non-interactive shell;
- verify the exact workdir, data, cache, and persistent-output mounts;
- use LF-only shell files and run `bash -n`;
- extract the uploaded bundle into a fresh local test directory and run its installed validator;
- include every literal helper referenced by the entrypoint;
- check that a model-specific bundle validator accepts its declared model scope;
- after launch, verify the child command line contains the expected workdir/cache path.

With `launch_policy = product_default`, Pro resolves to
`manual_after_preflight`: omit `start_command`, start the worker, run the
plan-bound preflight, then launch through SSH. A Pro `start_command` failure
does not fail instance startup. Elastic resolves to `embedded_preflight`; its
catalog `preflight_cmd` is sent as `preflight_cmd && cmd`, so a failed gate
prevents the full foreground command.

For a finite Elastic container, keep the registered command in the foreground. Command exit owns the container lifecycle, so a backgrounded training process can leave the platform believing the run is finished. Write checkpoints/results to the prepared persistent destination before exit; the five-second shutdown hook is suitable only for a small final flush.

For Pro, run long work in `screen`, `tmux`, a Jupyter terminal, or another process owner that survives SSH disconnect. Keep a named PID/log/marker and an explicit checkpoint path. Power cycling is allowed only when the workload declared restart support.

## Bounded observation

Control-plane state:

```text
autodl-pilot resources
autodl-pilot resource-inspect pro INSTANCE_UUID
autodl-pilot resource-inspect elastic DEPLOYMENT_UUID --container-uuid CONTAINER_UUID
```

Runtime state:

```text
autodl-pilot resource-inspect pro INSTANCE_UUID --runtime \
  --workdir WORKDIR --required-free-bytes BYTES
```

Short supervised window:

```text
autodl-pilot resource-watch pro INSTANCE_UUID --samples 3 --interval 60 \
  --runtime --hourly-price-cny PRICE_PER_GPU --gpu-count GPU_COUNT \
  --billing-started-at ISO_TIME \
  --budget-cny BUDGET --deadline-at ISO_TIME
```

The built-in runtime observation reports machine capacity and utilization. Scientific progress still comes from the workload's own PID, log, row/step counter, checkpoint timestamp, and completion marker. Use both. A live GPU with an unchanged checkpoint may be hung; a low-utilization job may be data-bound rather than broken.

`--hourly-price-cny` is per GPU; estimated cost is elapsed hours times that price times `--gpu-count`. `resource-watch` returns review alerts at the budget or deadline and never stops automatically. Decide whether the current evidence supports continuing, checkpointing and stopping, changing a transport route, expanding a stopped Pro disk, or returning to a new approved hardware plan.

## Close without losing the experiment

1. Flush the latest required checkpoint and result.
2. Confirm the files are readable at the persistent destination or retrieve them locally.
3. Stop the Elastic deployment/container or power off Pro through a previewed action.
4. Re-read provider state because a lost mutation response is ambiguous.
5. Retain a powered-off Pro worker when warm cache/environment value exceeds its disk charge; otherwise preview release.
6. Delete/release only after recovery is no longer needed.

Store a non-secret run receipt when creating a resource so a later process can reconcile the correct provider family and ID without depending on one web-console list.
