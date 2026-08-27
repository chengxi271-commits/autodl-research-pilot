# Decision policy

## Hard constraints first

Reject a candidate before scoring when it misses minimum VRAM, GPU count, current availability, the conservative budget ceiling, or the conservative deadline. Offline offers must already be checked for workload/image/CUDA compatibility. The Enterprise live path additionally asks the stock API for a CUDA range plus CPU/RAM bounds, but it still does not infer framework compatibility from a GPU name. Do not add multi-GPU memory unless the workload actually supports the required sharding strategy.

For GPU offer `g` and GPU count `n`, the planner estimates:

```text
effective_speed = relative_throughput_g * (1 + (n - 1) * parallel_efficiency)
compute_hours   = baseline_gpu_hours / effective_speed
expected_hours = queue_hours + setup_hours + transfer_hours + compute_hours
modeled_cost   = fixed_cost + billed(setup_hours + transfer_hours + compute_hours) * hourly_price_per_gpu * n
```

The conservative estimate discounts throughput according to evidence quality. A measured observation on the same workload receives the smallest discount; a generic estimate receives the largest. Setup and transfer time are billable for a newly rented instance. AutoDL time is rounded to seconds and a positive usage record has a ¥0.01 minimum charge. `modeled_cost` includes storage or other fees only when the operator supplies them as `fixed_cost`; it is not an account spending cap.

## Policies

- **Economy:** minimize conservative total bill; use time as the tie-breaker.
- **Balanced:** choose on the cost-time Pareto frontier using `0.45 × normalized cost regret + 0.55 × normalized time regret`. This gives a small explicit edge to a faster, dearer GPU when the time saving justifies its total-cost premium.
- **Time:** minimize conservative completion time under the budget; use cost as the tie-breaker.
- **Custom:** use the normalized cost/time weights supplied in `[project.custom_weights]` or `[policy.custom_weights]`.

Always expose the frontier rather than pretending the policy is the only rational choice.

## Calibration

Recommend a short paid calibration only when all of these are true:

1. throughput evidence is not workload-measured;
2. plausible throughput uncertainty can change the winner;
3. the full run is long enough that the expected wrong-choice cost exceeds the calibration.

A short task or an obvious winner does not need ceremonial calibration.

After a comparable successful run, write the observation back to the matching catalog profile. Separate setup/transfer from compute, calculate `performance_factor = reference_compute_time / observed_compute_time`, and update the overhead estimates. Raise `performance_confidence` only after repeatable runs with the same model, data path, precision, and batch semantics. Keep failed, OOM, or scientifically changed runs as diagnosis evidence rather than calibration data.
