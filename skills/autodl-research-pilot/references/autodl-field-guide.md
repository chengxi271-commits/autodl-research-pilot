# AutoDL field guide for research runs

This guide translates the official AutoDL documentation into decisions the Skill can make. It was checked on 2026-08-28. Hardware availability, product limits, and prices can change; live API responses or the current console remain authoritative for the current account.

## Product and API map

| Need | Enterprise Elastic | Personal Pro |
|---|---|---|
| Pre-allocation availability | Filtered regional stock API | Console |
| Pre-allocation price control | `price_from` / `price_to` filters | Current console quote; no public create-time price cap |
| Image selection | Private-image API for account images; API appendix for public UUIDs | Private-image API for account images; API appendix for public UUIDs |
| Create | `Container`, `Job`, or `ReplicaSet` deployment API | Pro pay-as-you-go create API |
| Observe | Deployment/container list and events | Instance list/status/snapshot |
| Stop | Stop/delete deployment | Power off, then optional release |
| Data plane | SSH plus local/file storage | SSH plus local/file storage |

The API host is `https://api.autodl.com`; the developer token is the raw `Authorization` value. API control does not replace SSH transfer, the workload smoke test, checkpoint validation, or result retrieval.

Official API sources: [Common API](https://www.autodl.com/docs/common_api/), [Container Instance Pro API](https://www.autodl.com/docs/instance_pro_api/), and [Elastic Deployment API](https://www.autodl.com/docs/esd_api_doc/).

## Selecting compute

Apply these decisions in order:

1. **Fit:** per-GPU VRAM, framework/CUDA support, CPU RAM, image, and data paths.
2. **Finish:** conservative same-workload throughput, setup/transfer time, deadline, and measured multi-GPU efficiency.
3. **Pay:** total billed time at an enforceable Elastic ceiling or a current Pro quote, plus known storage charges.

AutoDL allocates CPU and memory in proportion to GPU count and states that GPUs are exclusive to an instance. Its general guidance is roughly 4–8 logical CPU cores per GPU for asynchronous loading, but observed workload behavior wins over that rule of thumb. A process may be killed when container RAM crosses its hard limit; that symptom should not be diagnosed as insufficient GPU VRAM.

Ampere-class and newer models listed by AutoDL require a framework compatible with CUDA 11.1 or later. Treat the chosen image/framework build, not the host driver's maximum CUDA display alone, as the executable environment contract.

The official performance table is useful for initial ordering, but its tests use one GPU and synthetic data resident in memory. It omits CPU preprocessing and extra I/O. A short run of the actual model, precision, batch semantics, and data pipeline gives better `performance_factor` evidence.

Sources: [GPU selection](https://www.autodl.com/docs/gpu/) and [official GPU performance tests](https://www.autodl.com/docs/gpu_perf/).

## Enterprise Elastic semantics

The stock endpoint filters by region, GPU name, CUDA range, container CPU/RAM range, and price band. Its response reports idle/total cards per model; it does not return a precise quote, VRAM, or a guarantee that multiple idle cards share one host. `memory_size_*` means container RAM, not GPU VRAM.

Use a catalog profile to join three distinct facts:

- API stock supplies current availability under the requested filters.
- The catalog supplies stable GPU VRAM and workload-specific performance evidence.
- `price_to` supplies the maximum hourly price the deployment may accept; the scheduler models that ceiling, so actual cost may be lower.

AutoDL offers `Container` for one bounded run, `Job` for independent finite tasks, and `ReplicaSet` for a continuously available service. The v0.2 live planner deliberately generates only the first of these.

For a finite run, `cmd` stays in the foreground. When it exits, the container stops. Do not append `&`; add `sleep infinity` only for an interactive diagnostic or service. Prefer a versioned shell script for multi-step setup, `cd` to an explicit directory, and invoke `/root/miniconda3/envs/ENV/bin/python` directly when needed.

Elastic local disks are not persistent after stop and the stopped container cannot be restarted. Without reuse they are released immediately; a reuse cache may retain leftovers but is not guaranteed storage. Persist artifacts before the command exits. `cmd_before_shutdown` has a five-second timeout, so it may flush a small file but should not carry a large checkpoint transfer.

When `reuse_container=true`, AutoDL may start a cached stopped container without restoring its local files to the image baseline. Clean or recreate the run-specific working directory before staging input unless deliberate cache reuse is part of the run contract.

Sources: [Elastic deployment](https://www.autodl.com/docs/elastic_deploy/), [Elastic best practices](https://www.autodl.com/docs/elastic_deploy_practice/), and [Elastic Deployment API](https://www.autodl.com/docs/esd_api_doc/).

## Storage, images, and environment

- `/root/autodl-tmp` is fast local data storage: suitable for unpacked training data and scratch files, not the only copy of a result.
- `/root/autodl-fs` is file storage shared by instances in the same region and remains after release. Prepare it in every allowed Elastic region before deployment, or narrow `dc_list` to one prepared region. A running Pro instance initialized later can mount it after a restart. File storage has redundancy but lower I/O performance; copy hot data local before training. Many small files perform poorly and consume the documented inode limit, so archive them when appropriate.
- System and local data disks do not provide redundant backup. A Pro instance continuously powered off for 15 days may be released with its data deleted. Back up irreplaceable code, checkpoints, and results.
- A saved Pro image captures the system-disk environment. Save only after shutdown. Switching images clears the system disk but not the data disk. AutoDL does not support importing an arbitrary external image through these public flows.
- Put stable dependencies in an image. Keep frequently changing code, datasets, and outputs in persistent storage or source control so image pulls and rebuilds stay bounded.

Sources: [data overview](https://www.autodl.com/docs/instance_data/), [file storage](https://www.autodl.com/docs/fs/), [local data disk](https://www.autodl.com/docs/local_disk/), [images](https://www.autodl.com/docs/image/), and [dependency installation](https://www.autodl.com/docs/deps/).

## Running and diagnosing

For Pro runs launched over SSH, use `screen`, `tmux`, or a Jupyter terminal. Redirect output to a durable log and use `tail -f`. For Elastic finite tasks, the foreground `cmd` owns the lifecycle; a terminal multiplexer is not the default.

Diagnose the measured bottleneck before upgrading hardware:

- `nvidia-smi -l 1` at 0%: confirm the process uses the GPU and the framework can load CUDA.
- Stable GPU utilization above about 90%: more GPU compute may reduce time; compare the total bill or measure multi-GPU scaling.
- Low, oscillating utilization: inspect CPU saturation, DataLoader workers, preprocessing, disk/file-storage throughput, batch size, synchronization, and overly frequent saves.
- CUDA OOM: check stale processes and test batch size 1, then decide between larger VRAM and an explicitly approved sharding/precision change.
- Process `Killed` with host memory near its limit: select more container RAM or reduce host-memory use.

Sources: [performance diagnosis](https://www.autodl.com/docs/perf/), [common questions](https://www.autodl.com/docs/qa/), [GPU troubleshooting](https://www.autodl.com/docs/qa3/), and [long-running processes](https://www.autodl.com/docs/daemon/).

## Billing and stopping

Pay-as-you-go GPU time runs from power-on to power-off regardless of utilization, is measured to the second, and has a ¥0.01 minimum charge. Paid data disk and file-storage charges can continue after GPU power-off. Include them when material; do not imply that shutting down the GPU ends every account charge.

For a Pro command of uncertain duration, `/usr/bin/shutdown` can stop GPU billing: `;` shuts down after success or failure, while `&&` shuts down only after success. Select deliberately from the failure/checkpoint policy, and keep logs outside transient terminal output. API power-on supports GPU mode; lower-cost no-card mode is a console workflow.

Verify the expected result/checkpoint is readable before permanent release or Elastic deletion. When retrieval is incomplete, stop compute and keep recoverable storage rather than deleting it.

Close the scheduling loop after a comparable successful run. Read the actual Elastic container `price` field (documented as CNY × 1000), separate setup/transfer from compute, and retain throughput plus GPU/CPU/RAM/I/O observations. For a fixed reference profile, use `reference_compute_time / observed_compute_time` as the measured performance factor. Increase confidence only after repeatable runs under the same model, data path, precision, and batch semantics; failed or scientifically changed runs should not recalibrate throughput.

Sources: [billing](https://www.autodl.com/docs/price/) and [saving money](https://www.autodl.com/docs/save_money/).
