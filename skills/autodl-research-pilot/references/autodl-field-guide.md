# AutoDL field guide for research runs

Checked against the official AutoDL documentation on 2026-09-04. Live inventory, account permissions, product limits, and prices can change; use current API responses or the current console for volatile facts.

## Product decision

| Workload need | Prefer | Reason |
|---|---|---|
| Capable local GPU or a warm existing worker | Local/existing | Avoid allocation, environment, and transfer overhead |
| Interactive development, Jupyter, restart/resume, retained environment, or large system disk | Personal Pro | Restartable instance with expandable system disk and retained powered-off state |
| Finite non-interactive batch whose workspace/cache plus headroom fit 50 GB, durable output prepared in-region, embedded preflight | Enterprise Elastic `Container` candidate | API stock and `price_to`, command-owned finite lifecycle |
| Independent finite tasks | Consider Elastic `Job` | Documented product, outside the current generated-plan path |
| Long-lived service | Consider Elastic `ReplicaSet` | Documented service semantics, outside the current generated-plan path |

Hourly GPU price is only one term. Compare cold-start transfer/setup, retained cache value, disk charges, expected compute time, and the cost of a failed capacity or network assumption. When both Pro and Elastic pass product admission, compare their source plans with `portfolio-plan`; the live Elastic catalog is not a default choice.

Official API sources: [Common API](https://www.autodl.com/docs/common_api/), [Container Instance Pro API](https://www.autodl.com/docs/instance_pro_api/), and [Elastic Deployment API](https://www.autodl.com/docs/esd_api_doc/).

## Workload admission contract

`workload-inspect` reads the required VRAM field plus four project tables before a backend is recommended:

```toml
[project]
min_vram_gb = 24              # other scheduler/project fields are omitted here

[project.runtime]
mode = "batch"                 # batch | interactive | service
phase = "full"                 # audition | full
launch_policy = "product_default" # product_default | manual_after_preflight | embedded_preflight
requires_jupyter = false
requires_restart = false

[project.capacity]
system_required_gb = 20        # runtime, installed packages, system-side assets
local_hot_required_gb = 30     # workspace demand, charged to storage.workspace
cache_required_gb = 8          # charged to storage.cache
persistent_required_gb = 10    # checkpoints/results that must survive stop
headroom_gb = 8                # margin added once per actual filesystem group
workspace_expected_inodes = 20000
persistent_expected_inodes = 5000
min_cpu_cores = 8
min_ram_gb = 32
ram_working_set_gb = 24
min_gpu_count = 1

[project.storage]
workspace = "/root/autodl-tmp/run"
cache = "/root/autodl-tmp/cache"
persistent_output = "/root/autodl-fs/run"
prepared_regions = ["REGION"]
file_storage_ready = true

[project.network]
download_gb = 12
sources = ["huggingface", "pypi"]
primary_download_source = "huggingface"
cache_ready = false

[project.network.observed_mbps_by_region]
westDC2 = 80                    # primary-source observation in this region
```

Missing fields produce a structured incomplete result. Present but malformed fields fail immediately. `phase = "audition"` permits the bounded measurement that supplies missing regional evidence; a `full` plan requires it. `product_default` resolves to `manual_after_preflight` for Pro and `embedded_preflight` for Elastic. A single-region contract may use the `observed_mbps` shorthand, while a multi-region contract uses `observed_mbps_by_region`. The measurement belongs to `primary_download_source`; package-index and model-source rates are not averaged into one ETA.

The result derives Pro system-disk expansion, checks Elastic's fixed local disk and file-storage inode bound, records prepared regions, chooses command-scoped source strategies, and estimates conservative transfer time at 70% of the primary source's regional observation. When both products fit, it returns both in `compatible_backends`, leaves `recommended_backend` empty, and requires a `portfolio-plan` cost/time comparison.

Count all simultaneous storage consumers, not only the final model directory:

```text
installed runtime
+ model/download cache
+ materialized model files
+ dataset and unpacking workspace
+ retained checkpoints
+ result/log staging
+ temporary download/extract copies
+ headroom
```

If hard links or a provider-prepared cache eliminate a duplicate, reflect that in the measured contract rather than assuming it.

## GPU, CPU, and memory fit

Reject a candidate before scoring when any required model, precision, sequence length, batch, optimizer state, activation/KV cache, or sharding mode does not fit its **per-GPU** VRAM. Do not add memory across GPUs unless the workload actually implements and has tested that sharding strategy.

The official GPU table is useful for an initial prior, but its published measurements use one GPU and synthetic in-memory input. A representative run of the actual model, precision, batch semantics, and data path gives better performance and peak-memory evidence. The host driver's displayed CUDA ceiling does not prove that the selected image, framework wheel, and extensions are mutually compatible.

AutoDL's general guidance is roughly 4–8 logical CPU cores per GPU for asynchronous loading. Use it only as a starting point. Low or oscillating GPU utilization should lead to CPU, DataLoader, storage, and synchronization inspection before buying a faster GPU. Host-RAM kills and CUDA OOM are different failures.

Sources: [GPU selection](https://www.autodl.com/docs/gpu/), [GPU performance tests](https://www.autodl.com/docs/gpu_perf/), [performance diagnosis](https://www.autodl.com/docs/perf/), and [GPU troubleshooting](https://www.autodl.com/docs/qa3/).

## Disk and persistence

### Pro

The documented create API accepts 0–500 GB of additional system disk over the 30 GB default. Capacity follows paths:

```text
system role   = system_required_gb
              + workspace demand when storage.workspace is on the system disk
              + cache demand when storage.cache is on the system disk
              + persistent demand when storage.persistent_output is on the system disk

create expansion = ceil(system role + headroom_gb - 30 GB), clamped at zero
```

`/root/autodl-tmp` maps to the local data role; `/root/autodl-fs` and `/root/autodl-nas` map to external storage; other writable paths map to the system role. Moving a cache therefore changes the create-time expansion. A data-role requirement above the default 50 GB is not made feasible by expanding the system disk, because Developer Pro create has no data-disk size field.

For an already allocated, stopped Pro instance, v0.3's optional console compatibility can preview and apply an observed system-disk expansion route only after explicit opt-in. `pro-disk-expand --required-free-gib REQUIRED [--current-free-gib CURRENT]` takes a root-filesystem free-space target and derives the increment as `ceil(required - current)`; it does not take the create-time expansion value.

After boot, verify the filesystem that actually contains the workdir. Provider-reported expansion bytes and `df` totals are different quantities because filesystem overhead and mount behavior intervene. Capacity admission therefore uses actual available bytes and inodes. A large nominal total never overrides insufficient `df` free space.

### Elastic

The current `Container` product exposes a fixed 50 GB local disk in the implemented contract. Workspace and cache must map to `/root/autodl-tmp`; their combined demand plus headroom must fit 50 GB. Persistent output must map to a prepared external mount. Container-local files disappear after stop, and a stopped container cannot be restarted. `reuse_container` may expose old cache state but is not durable storage.

Elastic uses an embedded gate because allocation immediately starts its command. With `product_default`, the catalog must supply `preflight_cmd`; the payload executes `preflight_cmd && cmd`. Check mounts, actual free capacity/inodes, runtime and frozen inputs in that first command so a failed gate never reaches the large download or model load.

### Shared storage and regions

- `/root/autodl-tmp` is fast local data/scratch. It is not the only copy of a checkpoint or result.
- `/root/autodl-fs` is persistent file storage shared within a region. Initialize and stage it in every allowed region, or restrict the plan to the prepared region.
- File storage is slower for hot training I/O and has an inode limit. Archive many small files when the supported data path would otherwise cross it.
- A saved Pro image captures the system disk after shutdown; it does not replace a backup of irreplaceable results.

Sources: [instance data](https://www.autodl.com/docs/instance_data/), [file storage](https://www.autodl.com/docs/fs/), [local data disk](https://www.autodl.com/docs/local_disk/), and [images](https://www.autodl.com/docs/image/).

## Network strategy on the allocated worker

Network behavior varies by region, origin, file, and time. Probe the selected worker before a multi-gigabyte transfer; a successful metadata request does not prove that one long weight-shard response will finish.

Use source-specific, command-scoped routing:

| Source | First comparison | Large-transfer response |
|---|---|---|
| pip/conda | Appropriate package index with proxy variables unset | Longer timeout/retry only after route exists; cache or stage wheels when setup dominates |
| Hugging Face | Direct versus `source /etc/network_turbo`; disable Xet when proxy-incompatible | Exact revision, resumable HTTP/LFS ranges, bounded concurrency and retry |
| GitHub | Direct versus command-scoped network turbo | Resume an immutable release asset or stage it locally |
| ModelScope/mirror | Use only when the exact model/file identity is available | Compare measured throughput; never assume a mirror is faster |
| `/root/autodl-fs` or OSS | Same-region path | Copy hot data local, then persist outputs back |

Observed failures that must change the plan include:

- route unreachable: switch route before increasing timeouts;
- 401/403: resolve access instead of retrying transport;
- repeated peer-close with partial progress: preserve valid ranges and retry smaller chunks;
- zero progress: change route or stage from a prepared source;
- package install succeeds but model transfer fails: treat dependency and weight transport as separate phases.

`runtime-preflight --network` requires and probes every entry in `sources`, up to eight sources per call; the primary source alone supplies the rate used for regional ETA. Each route requests bytes `0-1048575`, accepts at most 1 MiB, uses a 10-second CLI timeout, and has a 30-second probe ceiling. Hugging Face and GitHub may each run direct and network-turbo routes, for at most 2 MiB per source. Other sources use one route. Bind an unknown or private source with repeatable `--network-source-url SOURCE=HTTPS_URL`; a missing mapping blocks network preflight. A telemetry-only inspection may omit `--network`, but that does not admit the full transfer.

`autodl-resumable-http` is the installed helper for one large HTTP object. It proves range support and requires a strong ETag, Last-Modified, or authoritative `--sha256` before reusing chunks of a non-empty object. Its identity record binds the sanitized URL, length, validator and optional digest; requests use `If-Range`, so changed identity refuses old chunks. It defaults to 32 MiB chunks with bounded workers/retries, validates response intervals and lengths, and publishes the assembled file atomically. URL queries and credentials are not persisted, and no checksum sidecar is created without an expected digest.

AutoDL notes that `/etc/network_turbo` is not guaranteed stable and can slow unrelated sources. Source it only for the command that benefited in the current probe, not globally for package installation and every subprocess.

Source: [AutoDL network acceleration](https://www.autodl.com/docs/network_turbo/).

## Runtime observation

`resources` gives one typed inventory across Pro and Elastic while keeping their provider IDs and capabilities distinct. `resource-inspect --runtime` requests the provider connection snapshot with secrets revealed only in memory, opens one SSH session, and returns sanitized observations.

The one-shot runtime probe prefers Python plus NVML when available, then falls back to procfs, `df`, and `nvidia-smi`. It reports:

- CPU logical count and load averages;
- total and available RAM;
- root, `/root/autodl-tmp`, `/root/autodl-fs`, and expected-workdir bytes/inodes;
- GPU model, memory used/total, utilization, power, and temperature where supported;
- optional bounded HTTPS connectivity/throughput evidence.

Pass the approved plan to `runtime-preflight` so actual GPU count/model and region are checked in addition to workload minima: Elastic must equal its exact selected region, while Pro must fall inside the approved `data_center_list`. Provider `running` plus API CPU/RAM fields is useful control-plane state, not proof that the scientific process is alive. Combine it with process/log/checkpoint progress from the workload. `resource-watch` is deliberately bounded to 1–60 samples and reports elapsed-cost/deadline alerts; it does not execute an automatic stop. Its hourly-price input is per GPU, and estimated cost multiplies by the supplied GPU count.

Read [remote-runtime.md](remote-runtime.md) for the execution and packaging handoff.

## Environment and launch closure

Base images differ. Do not assume the non-interactive shell initialized Conda or even exposes `python3`. Resolve, in order, the configured interpreter, `python3`, `python`, and a known installed absolute path; otherwise stage the runtime before the paid model phase.

For a full Pro run, `product_default` means `manual_after_preflight`: leave `start_command` absent, start the instance, run `runtime-preflight --plan`, then launch through SSH. AutoDL does not make instance startup depend on `start_command` success. For Elastic it means the embedded `preflight_cmd && cmd` gate described above.

For Windows-to-Linux bundles:

- write shell members with LF endings and run `bash -n`;
- include literal helper dependencies referenced by the entrypoint;
- extract the bundle in a fresh local directory and run the same installed-bundle validator that will run remotely;
- make a model-bound validator accept the declared single-model manifest rather than requiring an unrelated full panel;
- verify the child process received the intended workdir/cache path before counting a long transfer as started.

These checks are narrow responses to observed zero-output failures: missing Python, a final CR contaminating a shell argument, an omitted helper file, and a validator expecting the wrong bundle shape.

Sources: [dependency installation](https://www.autodl.com/docs/deps/) and [long-running processes](https://www.autodl.com/docs/daemon/).

## Billing, retention, and learning

GPU billing is based on powered-on time rather than utilization. Include setup and transfer in a new worker's bill. `price_to` bounds Elastic's accepted hourly price but not cumulative spend; Pro has no documented create-time max-price field. `resource-watch` can estimate elapsed compute cost from an observed price and raise a review alert, but stopping remains a human-confirmed action.

After success, verify the checkpoint/result and stop GPU billing. Decide separately whether to retain or release. A powered-off Pro instance preserves its environment and can avoid another large download, while paid disk storage continues and a continuously stopped instance may be released after 15 days. Compare that retention cost with the expected cold-start rebuild.

Update a GPU/region profile only from a comparable successful run. Record setup, transfer, compute, peak memory, and the observed CPU/GPU/I/O bottleneck. Failed, OOM, changed-precision, or changed-data runs remain diagnostic evidence rather than throughput calibration.

Sources: [billing](https://www.autodl.com/docs/price/), [saving money](https://www.autodl.com/docs/save_money/), and [Elastic best practices](https://www.autodl.com/docs/elastic_deploy_practice/).
