# Design

AutoDL Research Pilot separates scientific admission, resource selection, provider control, and runtime evidence. This keeps an API-successful allocation from being mistaken for a runnable or completed experiment.

## End-to-end flow

```mermaid
flowchart TD
    R[Research contract] --> W[Workload admission<br/>runtime, capacity, storage, network]
    W --> L{Local or warm worker<br/>fits deadline?}
    L -->|yes| U[Use existing compute]
    L -->|no| P{Product fit}
    P -->|one compatible product| SP[Selected source planner]
    P -->|both compatible| PF[Pro and Elastic portfolio]
    PF --> SP
    SP --> C[Capability diagnosis]
    C --> S[GPU/time/cost plan<br/>and Pareto alternatives]
    S --> V[Exact zero-mutation preview]
    V --> H{Human confirms?}
    H -->|no| V
    H -->|yes| A[Create or start once]
    A --> Q[Non-secret run receipt]
    Q --> I[Provider state + one-shot SSH preflight]
    I --> T[Short workload and transport audition]
    T --> D{Continue, stop,<br/>change transport, expand, or replan}
    D -->|continue| X[Run and bounded observation]
    D -->|new resource facts| S
    X --> O[Checkpoint/result verification]
    O --> Z[Stop or power off]
    Z --> K{Retain warm state?}
    K -->|yes| RET[Stopped Pro / persistent artifact]
    K -->|no| DEL[Separate release/delete confirmation]
```

## Module map

| Module | Responsibility | Excluded responsibility |
|---|---|---|
| `workload.py` | Validate runtime phase/launch policy, path-mapped capacity/storage, required sources and regional primary-source transfer evidence; determine product compatibility | API calls, remote mutation, GPU ranking |
| `scheduler.py` | Deterministic feasibility, conservative cost/time, profiles, Pareto frontier | Provider I/O and product-specific storage semantics |
| `portfolio.py` | Compare feasible Pro/local and Elastic source plans when both products fit | Creating a provider request or bypassing a source-plan replan |
| `live.py` | Join Elastic wallet/stock/images/deployments to supported workload profiles and build one exact Container payload | Personal-Pro market discovery and runtime health |
| `plans.py` | Validate an offline Pro plan and construct a bounded create preview/request | Guessing missing account-specific fields |
| `autodl_api.py` | Documented Developer API, redaction, error classification, bounded read retry, one-attempt mutations | Browser-session fallback and SSH |
| `console_session.py` | Explicitly enabled, undocumented Pro console compatibility for observed recovery routes | Automatic activation, Elastic, console create/release |
| `control.py` | Select Developer, console, or explicit auto Pro control plane and retain the last selected backend | Collapsing the documented and compatibility contracts |
| `resources.py` | Typed Pro/Elastic inventory, capability diagnosis, normalized provider observations, bounded watch and receipts | Treating one web page as global inventory |
| `remote.py` | In-memory SSH connection extraction and one fixed runtime preflight | Arbitrary remote command execution or an unbounded daemon |
| `resumable_http.py` | Identity-bound, validated HTTP range download and atomic assembly | Choosing an origin or inventing an object checksum |
| `credentials.py` | Optional OS-keyring providers for developer and console credentials | Writing secrets into project files |

CLI and MCP are presentation adapters over these modules. Preview/confirmation behavior belongs in the domain clients rather than only in the CLI, so another caller cannot bypass it accidentally.

## Workload admission before scheduling

The scheduler's original inputs answer “which feasible GPU is preferable?” They cannot determine whether a workload needs a restartable product, whether 50 GB local storage is enough, or whether a region has its persistent data. `inspect_workload()` resolves those questions first.

The required VRAM field and four explicit tables describe:

- per-GPU VRAM, runtime mode, audition/full phase, product-default or explicit launch policy, Jupyter, and restart requirements;
- system, workspace, cache, persistent and headroom capacity, split inode demand, CPU, RAM working set and GPU count;
- concrete workspace/cache/output paths and prepared regions;
- every required source, a primary download source for ETA, cache state, and measured Mbps per region.

Capacity follows paths. `/root/autodl-tmp` is the data role,
`/root/autodl-fs` and `/root/autodl-nas` are external roles, and other writable
paths are system-disk demand. Pro create-time expansion covers the system role;
Elastic requires workspace/cache on its fixed 50 GB data disk and output on a
prepared durable mount. Runtime admission groups paths that land on the same
device, sums their demand, then adds headroom once.

`product_default` resolves to `manual_after_preflight` for Pro and
`embedded_preflight` for Elastic. If both products are compatible, workload
inspection intentionally returns no recommendation. The caller generates both
source plans and uses `portfolio-plan`; a non-selected source candidate must be
replanned before it becomes an executable request.

This layer complements `min_vram_gb` and throughput evidence in the scheduling plan. VRAM remains per-GPU unless the workload supplies a real sharding and scaling contract.

## Control-plane reliability

### Documented API

`AutoDLClient` resolves its credential only when executing a request. It classifies provider and transport failures so retry policy follows meaning:

- bounded retry for transient reads;
- no automatic retry for mutations;
- controlled GET body-to-query fallback only for request-shape failures;
- authentication refresh and product-specific permission handling as separate decisions.

The error retains the provider `request_id` while recursively redacting tokens and connection fields.

### Explicit console fallback

Some accounts can temporarily reach their Pro resources through the logged-in web console while Developer API authorization is rejected. `AutoDLConsoleSessionClient` captures that recovery path without describing it as official API support. It is disabled by default, requires an operator-supplied browser-session Authorization and AppVersion, and implements only observed Pro list/snapshot, power, and disk-expansion routes.

`ProControlPlane(mode="auto")` is explicit configuration, not a silent global fallback. It delegates supported Pro reads after an eligible failure. Confirmed lifecycle mutations stay on their selected control plane; after an ambiguous response the caller reconciles state and obtains a new preview instead of sending a second mutation through the console. It never redirects Enterprise Elastic calls or fabricates missing console create/release methods.

## One inventory across separate products

AutoDL exposes Pro and Elastic through different endpoint families and web-console views. `list_resources()` preserves this distinction while returning one inventory. Each entry includes `kind`, provider ID, state, region, hardware facts, resource surface, and relevant lifecycle capabilities. A failure on one product becomes a per-surface error rather than an empty global result.

Pro inventory entries keep `control_plane_family="pro"` separate from `observed_via`. The latter records `developer_api` or `console_compatibility`, so a compatibility response is never presented as documented-API evidence. Runtime SSH connection provenance carries the same backend label.

An optional non-secret run receipt records the resource kind and provider ID immediately after creation. Later monitoring can therefore reconcile the right endpoint family without depending on UI placement or a remembered terminal session.

## Runtime evidence over SSH

Provider status is useful for lifecycle reconciliation but cannot show whether a particular training process, filesystem, or GPU workload is healthy. `remote.py` asks the correct provider endpoint for a raw connection row with `reveal_secrets=True`, reduces it to an in-memory `SSHConnection`, and discards the raw response. Passwords are excluded from representations and returned JSON.

`inspect_runtime()` executes one fixed probe set:

1. find `python3`, `python`, or a known absolute interpreter;
2. prefer Python/procfs plus NVML metrics;
3. fall back to shell/procfs, `df`, and `nvidia-smi`;
4. inspect `/`, `/root/autodl-tmp`, `/root/autodl-fs`, and every configured path;
5. optionally run credential-free, range-limited HTTPS probes for every declared source.

Capacity is decided from actual available bytes/inodes after paths on the same
device are grouped. Passing `--plan` also checks GPU count/model and region:
Elastic must match the exact selected region; Pro must fall within the approved
data-center set. Provider allocation bytes and filesystem totals remain
separate observations.

`resource-watch()` repeats resource inspection only for a caller-bounded sample count. Its hourly-price input is per GPU, so the estimate is elapsed time times per-GPU price times approved GPU count. It can flag a budget/deadline review, but never stops automatically.

## Network as a schedulable phase

Transfer time is part of billable elapsed time on a cold worker. Workload admission records source-specific, command-scoped policy:

- pip/conda uses an appropriate package index without a globally inherited acceleration proxy;
- every declared source must have a built-in or caller-supplied probe URL;
- Hugging Face and GitHub compare direct with `/etc/network_turbo` on the allocated worker;
- large HTTP/LFS objects use resumable ranges when long responses terminate;
- same-region file storage/OSS is preferred for prepared bulk data.

Each route requests at most 1 MiB, uses a 10-second CLI timeout, and has a
30-second probe ceiling; one call accepts at most eight sources. Direct plus turbo
therefore reads at most 2 MiB for a supported source. Only
`primary_download_source` supplies the regional Mbps used for ETA; other source
probes are independent readiness checks. Before the offline Pro scheduler runs,
each AutoDL Pro offer's configured transfer time is floored at the slowest
measured primary-source ETA among its allowed data centers. Deadline, budget,
Pareto, and profile decisions therefore see the same regional evidence as
workload admission. A custom source is mapped with a repeatable
`--network-source-url SOURCE=HTTPS_URL` argument.

Mirrors are candidates, not constants. `autodl-resumable-http` binds chunks to
sanitized URL, object length and strong ETag/Last-Modified, or requires an
authoritative SHA-256 when those validators are absent. It stores that binding
in `.parts/object-identity.json`, sends `If-Range`, rejects identity drift,
keeps valid chunks, and atomically publishes one assembled output. URL queries
and credentials are not persisted; a checksum sidecar is not manufactured.

Dependency installation and model transfer remain separate phases because a fast package index does not prove that a multi-gigabyte model origin is reliable.

## Audition and replanning

The plan's performance factor is initially a workload-specific estimate. A short exact-workload audition produces setup, transfer, compute, memory, utilization, and progress measurements. Codex recomputes remaining ETA and cost, then presents a concrete decision:

```text
continue current worker
stop and retain checkpoint
change only transport
expand a stopped Pro disk
select another already reviewed tier
generate a new plan
```

No option silently changes model, precision, batch semantics, data, or evaluation. Comparable successful measurements update only the matching GPU/region profile.

## Execution closure

Elastic finite commands stay in the foreground. Its `preflight_cmd && cmd`
checks mounts/capacity/runtime before the expensive phase and persists results
before exit. Pro full runs omit `start_command`, power on, pass the approved
plan to remote preflight, then launch under an SSH-independent process owner;
AutoDL does not tie instance-start success to `start_command` success. Both
paths validate the intended Python entrypoint, workdir, and package closure.
Linux shell bundles generated on Windows use LF endings and are syntax-checked;
the installed bundle validator runs locally against a fresh extraction.

Stop/power-off follows readable checkpoint/result evidence. Permanent release/delete is a later confirmation because recovery status is known only after the run. A powered-off Pro environment may be worth retaining when it avoids another large setup, while disk charges remain part of that decision.

## Current scope

v0.3 intentionally does not provide:

- a documented Pro marketplace price/stock catalog;
- automatic discovery of ordinary manually selected marketplace instances;
- generated Elastic Job/ReplicaSet or same-host multi-GPU plans;
- an automatic background stop daemon;
- console compatibility create/release routes;
- arbitrary SSH command execution.

These are explicit boundaries rather than implied capabilities.
