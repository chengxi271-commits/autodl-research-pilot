<p align="center">
  <img src="assets/logo.svg" width="680" alt="AutoDL Research Pilot">
</p>

<p align="center">
  <strong>Let Codex choose when to rent an AutoDL GPU, which GPU to use, and what the run is likely to cost.</strong>
</p>

<p align="center">
  <a href="https://github.com/chengxi271-commits/autodl-research-pilot/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/chengxi271-commits/autodl-research-pilot/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB">
  <a href="LICENSE"><img alt="Apache-2.0" src="https://img.shields.io/badge/License-Apache--2.0-green.svg"></a>
</p>

<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a>
</p>

# AutoDL Research Pilot

AutoDL Research Pilot is a Codex plugin and Python CLI for planning research GPU runs on AutoDL. Give it a workload, a set of available compute options, and your budget or deadline. It compares local GPUs, existing instances, and new rentals, then returns a recommendation with Pareto alternatives, expected and conservative time/cost estimates, and an AutoDL request preview.

Hourly price is often a poor proxy for experiment cost. Setup time, data transfer, multi-GPU scaling, and workload-specific throughput can make a faster, more expensive GPU the better deal. Research Pilot puts those factors in one plan and leaves the rental decision with the researcher.

## Highlights

- **One comparison across local and rented compute.** Local GPUs, existing instances, and AutoDL offers share the same scheduling model.
- **Workload-aware estimates.** Runtime predictions use measured or estimated performance on the same workload, plus setup, transfer, queue time, and multi-GPU efficiency.
- **Hard research constraints.** Memory, inventory, GPU count, budget, and deadline are checked before ranking; new rentals also require the project to be ready to run.
- **Expected and conservative views.** Lower-confidence inputs receive a wider heuristic allowance for time and cost.
- **Four scheduling profiles.** Choose `economy`, `balanced`, `time`, or custom cost/time weights.
- **Human approval at the point of purchase.** Instance creation, power-off, and release preview the request by default; the researcher reruns the command with `--confirm` after review.
- **CLI, MCP, and Codex Skill.** Planning entry points share one scheduler, while account and lifecycle tools use the AutoDL client directly.

## Quick start

### Windows PowerShell

```powershell
git clone https://github.com/chengxi271-commits/autodl-research-pilot.git
cd autodl-research-pilot

python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[mcp]"

autodl-pilot plan --project examples/project.toml --offers examples/offers.toml --profile balanced --output example.plan.json
autodl-pilot apply-plan --plan example.plan.json
```

### Linux / macOS

```bash
git clone https://github.com/chengxi271-commits/autodl-research-pilot.git
cd autodl-research-pilot

python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[mcp]"

autodl-pilot plan --project examples/project.toml --offers examples/offers.toml --profile balanced --output example.plan.json
autodl-pilot apply-plan --plan example.plan.json
```

The bundled example runs entirely offline. Its offers are illustrative, so the generated plan can be inspected but cannot be used to create a paid instance.

## Scheduling for total cost and completion time

The example describes a 30-hour reference workload that needs at least 24 GB of VRAM, must finish within 30 hours, and has a ¥140 budget. Under the `balanced` profile, the two-GPU fast option wins despite having the highest hourly price:

| Candidate | Conservative time | Modeled cost | Outcome |
|---|---:|---:|---|
| Local 16 GB GPU | 51.56 h | ¥0.00 | Rejected: memory and deadline |
| 1 × fast 32 GB GPU | 24.82 h | ¥99.28 | Pareto alternative |
| 2 × balanced 48 GB GPU | 22.26 h | ¥106.87 | Pareto alternative |
| **2 × fast 32 GB GPU** | **14.51 h** | **¥116.12** | **Selected** |

The selected run is expected to finish in 11.69 hours for ¥93.49. The conservative estimate expands that to 14.51 hours and ¥116.12 to account for uncertainty. Both numbers remain visible in the plan.

## How selection works

### 1. Describe the run

The project file captures the scientific workload and its operating limits: reference runtime, minimum VRAM, useful GPU count, scaling efficiency, budget, deadline, and readiness state. Model, data, seed, precision, batch semantics, and evaluation settings remain fixed while compute options are compared.

### 2. Add compute options

Each offer records the resource type, GPU model, VRAM, hourly price, availability, setup and transfer time, and a performance factor relative to the reference workload. Short workload-specific trials are the best source for `performance_factor`; peak FLOPS are rarely a reliable substitute.

### 3. Pick a profile

Candidates that miss a hard constraint are reported with a reason. Feasible candidates form a cost/time Pareto frontier, and the selected profile chooses one point from it.

| Profile | Preference |
|---|---|
| `economy` | Lowest modeled cost, with time as the tie-breaker |
| `balanced` | Cost/time trade-off with default weights 45% / 55% |
| `time` | Shortest completion time within budget |
| `custom` | User-supplied normalized cost/time weights |

The full model is documented in [Decision Policy](skills/autodl-research-pilot/references/decision-policy.md) and [Design](docs/DESIGN.md).

## From a plan to a live instance

### 1. Prepare current inputs

Copy the example files and replace the workload, image, region, and offer fields with values for the real run. Personal Pro API users currently supply pre-allocation prices from the AutoDL console; the public Pro API does not expose a live price catalog.

The CLI and MCP server read the token from the environment:

```powershell
# Windows PowerShell
$env:AUTODL_TOKEN = "YOUR_TOKEN"
```

```bash
# Linux/macOS
export AUTODL_TOKEN="YOUR_TOKEN"
```

You can query account-side data before planning:

```bash
autodl-pilot doctor --live
autodl-pilot api wallet
autodl-pilot api images
autodl-pilot api instances
```

### 2. Plan and review

```bash
autodl-pilot plan --project live.project.toml --offers live.offers.toml --output live.plan.json
autodl-pilot apply-plan --plan live.plan.json
```

The second command prints the create request without sending it. Review the GPU, count, image, region, command, estimated cost, and deadline. If the plan still matches the run you want, rerun it with confirmation:

```bash
autodl-pilot apply-plan --plan live.plan.json --confirm
```

After creation, read the allocated instance snapshot to check the current hourly price, then run the experiment and stop billing when the run ends:

```bash
autodl-pilot api snapshot INSTANCE_UUID
autodl-pilot api status INSTANCE_UUID
autodl-pilot power-off INSTANCE_UUID
autodl-pilot power-off INSTANCE_UUID --confirm
autodl-pilot release INSTANCE_UUID
autodl-pilot release INSTANCE_UUID --confirm
```

Commands without `--confirm` are previews. The CLI does not store approval state, so the preview-then-confirm sequence is carried by the researcher or the Codex Skill. `release` deletes the instance and is normally used after results and checkpoints have been retrieved.

## Configuration

A minimal workload looks like this:

```toml
[project]
name = "paper-ablation"
reference_runtime_hours = 30
prediction_confidence = 0.75
min_vram_gb = 24
max_gpus = 2
scaling_efficiency = 0.82
budget_cny = 140
deadline_hours = 30
profile = "balanced"

image_uuid = "IMAGE_UUID"
cuda_v_from = 118
expand_system_disk_by_gb = 20
data_center_list = ["REGION"]
stop_policy = "Power off after completion, failure, or deadline"

[project.admission]
scientific_go = true
smoke_passed = true
data_ready = true
environment_ready = true
checkpoint_ready = true
```

And one rental candidate:

```toml
[[offers]]
id = "autodl-candidate"
name = "Current AutoDL quote"
kind = "rent"
provider = "autodl"
gpu_model = "GPU_MODEL"
gpu_spec_uuid = "GPU_SPEC_UUID"
vram_gb = 48
available_gpus = 2
price_per_gpu_hour = 2.40
performance_factor = 1.0
performance_confidence = 0.8
setup_hours = 0.3
transfer_hours = 0.4
multi_gpu_efficiency = 0.88
quote_source = "current_console_quote"
quote_is_current = true
```

See [`examples/project.toml`](examples/project.toml) and [`examples/offers.toml`](examples/offers.toml) for complete annotated files. Storage or other known charges can be added through `fixed_cost`.

## Codex and MCP

Installing the `mcp` extra provides tools for planning, account reads, instance inspection, and lifecycle actions. The repository also ships a Codex Skill that teaches the agent how to gather workload evidence, compare candidates, and ask for approval at the right moment.

- [`.mcp.json`](.mcp.json) starts the server on Windows from the repository virtual environment.
- [`docs/mcp.unix.json`](docs/mcp.unix.json) is the Linux/macOS manifest; copy it to `.mcp.json` before loading the local plugin on those platforms.
- [`skills/autodl-research-pilot/SKILL.md`](skills/autodl-research-pilot/SKILL.md) contains the Codex workflow.

Load the repository as a local Codex plugin, then try:

> Use the current workload and AutoDL quotes to plan this experiment in balanced mode. Show the Pareto alternatives and the request preview. Wait for my approval before creating anything.

## CLI at a glance

| Command | Purpose |
|---|---|
| `autodl-pilot plan` | Compare candidates and write a plan |
| `autodl-pilot doctor` | Check local configuration and optional API access |
| `autodl-pilot api ...` | Read wallet, instances, images, stock, status, or snapshots |
| `autodl-pilot apply-plan` | Preview or create the selected rental |
| `autodl-pilot power-on` | Preview an instance start request in v0.1 |
| `autodl-pilot power-off` | Preview or stop an instance |
| `autodl-pilot release` | Preview or delete an instance |

Run `autodl-pilot --help` or `autodl-pilot COMMAND --help` for the complete command reference. Normal command results and controlled errors use JSON for easy composition.

## Current status

Version `0.1.0` covers scheduling and AutoDL Pro lifecycle control. Current limitations:

- Personal Pro prices are user-supplied before allocation and are not price locks.
- Budget, deadline, and stop policy are planning inputs; this release has no runtime watchdog or automatic shutdown.
- File transfer, remote job supervision, and checkpoint retrieval are not included yet.
- `power-on` is preview-only in the CLI and MCP in this release.
- Modeled cost includes additional storage or service charges only when they are supplied through `fixed_cost`.

AutoDL endpoint coverage and units are documented in [AutoDL API Boundaries](docs/AUTODL_API_BOUNDARIES.md). This is a community project and is not affiliated with AutoDL.

## Development

```bash
python -m unittest discover -s tests -v
```

The test suite covers the scheduler, configuration, plan execution, API client, CLI, and MCP tool discovery. CI runs on Python 3.11, 3.12, and 3.13.

Contributions are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md), and the [issue tracker](https://github.com/chengxi271-commits/autodl-research-pilot/issues). Prior work that informed the project is listed in [ACKNOWLEDGEMENTS.md](ACKNOWLEDGEMENTS.md).

## License

[Apache-2.0](LICENSE)

