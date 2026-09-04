# Decision policy

The decision has three layers: scientific admission, product fit, then GPU cost/time ranking. Do not score candidates that fail an earlier layer.

## 1. Scientific and workload admission

Freeze the model/data/evaluation contract and require a success artifact, smoke evidence, checkpoint/resume rule, budget, and deadline. Measure or declare:

- per-GPU VRAM for the exact precision, sequence length, and batch semantics;
- host RAM and useful CPU range;
- system, hot-local, persistent, temporary, and inode requirements;
- downloads, prepared caches, source endpoints, and prepared regions;
- expected compute on a reference device or a short comparable run.

Set `runtime.phase` to `audition` for that bounded measurement and to `full`
only after its inputs are ready. Use `launch_policy = product_default` while
comparing products: Pro resolves to manual launch after a bound remote
preflight; Elastic resolves to an embedded preflight before its foreground
command.

Prefer a capable local GPU or an already prepared worker when it can meet the conservative deadline. A market query is unnecessary when its result cannot change that decision.

## 2. Product fit

Map workspace, cache, and persistent-output demand through their configured
paths before judging disk fit. Reject Elastic `Container` when the workload is
interactive, a service, needs Jupyter/restart, does not use an embedded
preflight, exceeds 50 GB across the `/root/autodl-tmp` demands plus headroom, or
lacks prepared persistent output in the selected region. Pro create-time
expansion covers only system-role demand; a shortage on `/root/autodl-tmp`
requires another storage/product plan.

A finite batch that fits Elastic and has prepared regional persistence can proceed to live stock planning. A warm Pro instance may still be preferable when rebuilding or redownloading dominates; compare the retained-disk cost with the cold-start setup and transfer bill. If both products fit, do not make the existence of live Elastic stock a tie-breaker: generate both source plans under the same workload contract and run `portfolio-plan` over their feasible candidates.

## 3. Candidate ranking

For candidate `g` and GPU count `n`:

```text
effective_speed = relative_throughput_g * (1 + (n - 1) * parallel_efficiency)
compute_hours   = reference_gpu_hours / effective_speed
elapsed_hours   = queue_hours + setup_hours + transfer_hours + compute_hours
compute_cost    = billed(setup_hours + transfer_hours + compute_hours)
                  * hourly_price_per_gpu * n
total_cost      = fixed_cost + compute_cost
```

Use multi-GPU efficiency only when the exact workload has measured scaling and the selected product can place the GPUs as required. Enterprise idle-card counts alone are not same-host evidence.

Conservative time discounts throughput by evidence quality. Same-workload measurement gets the smallest discount; a generic GPU prior gets the largest. Transfer time uses `primary_download_source` measured on the candidate region; rates from package indexes and model/data origins are not pooled. For an AutoDL Pro offer with several allowed data centers, the scheduler raises its configured transfer time to at least the slowest available regional primary-source ETA before applying deadline, budget, Pareto, or profile logic. Every declared source must pass its own built-in or caller-supplied bounded probe before full network admission. AutoDL usage is billed to the second with a ¥0.01 minimum positive charge. `fixed_cost` includes known storage or setup charges only when supplied; it is not a provider-enforced spending cap. In `resource-watch`, hourly price is per GPU and cost is multiplied by the approved GPU count.

## Profiles

- **Economy:** minimize conservative total cost; time breaks ties.
- **Balanced:** choose on the cost/time Pareto frontier using `0.45 × normalized cost regret + 0.55 × normalized time regret`.
- **Time:** minimize conservative completion time under the budget; cost breaks ties.
- **Custom:** use the supplied normalized cost/time weights.

Expose the Pareto alternatives and the reason the selected product/GPU wins. A dearer hourly GPU can be cheaper overall when it materially reduces compute or avoids a long cold start.

## Audition and mid-run decision

Request a short audition only when uncertainty can change the product or GPU winner and the full run is large enough to justify it. Run the exact model/precision/batch/data path, then record:

```text
setup_seconds
transfer_bytes / transfer_seconds
completed_work / compute_seconds
peak_vram and peak_ram
GPU utilization and observed bottleneck
```

Update the remaining-work ETA and total-cost projection. Continue the current worker when it still meets budget/deadline; otherwise return one of the concrete choices to the researcher: stop, change only the transport route, expand a stopped Pro disk, move to another already approved tier, or create a new plan. Do not change the scientific workload to rescue a hardware decision silently.

After a comparable successful run, set `performance_factor = reference_compute_time / observed_compute_time` for the matching GPU, region, model, precision, batch, and data path. Raise confidence only after repeatable evidence. Failed, OOM, transport-bound, or scientifically changed runs remain diagnosis records rather than throughput calibration.
