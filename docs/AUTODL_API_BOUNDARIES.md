# AutoDL API implementation boundary

The concise operational boundary lives in [`skills/autodl-research-pilot/references/api-boundaries.md`](../skills/autodl-research-pilot/references/api-boundaries.md). This document maps that contract to v0.3 modules.

## Product surfaces

| Capability | Documented Pro Developer API | Documented Enterprise Elastic API | v0.3 behavior |
|---|---:|---:|---|
| Wallet | Yes | Same account endpoint | Read-only capability probe and planning bound |
| Existing resources | Pro list/status/snapshot | Deployment/container/event lists | Merged into a typed `resources` inventory without hiding product kind |
| New capacity | Pay-as-you-go Pro create | Deployment create | Preview first; explicit confirmation; non-secret receipt optional |
| Pre-allocation stock | No general Pro endpoint | Filtered regional GPU stock | Pro uses current human quote; Elastic joins live stock to a workload catalog |
| Hourly price bound | No create-time field | `price_to` | Elastic ceiling only; neither product provides a total-spend cap here |
| Disk admission | 30 GB system default; 0–500 GB create-time system expansion; no Developer-API data-disk size field | Implemented Container has a fixed 50 GB local disk | Map workspace/cache/output demand by path, group actual filesystems, and gate on real free bytes/inodes |
| Restart/Jupyter | Pro workflow | Current generated Container is finite and non-restartable | Interactive/Jupyter/restart requirements route to Pro |
| Full-run launch gate | Power on, plan-bound runtime preflight, then SSH launch; `start_command` success does not govern startup | Catalog `preflight_cmd && cmd` in one foreground lifecycle | `product_default` resolves separately for each product |
| Persistent output | Powered-off Pro state plus external backup | Same-region file storage or other prepared durable destination | Must be prepared and verified before stop/delete |
| Runtime metrics | Snapshot CPU/RAM/storage fields where present | Container control-plane fields/events | Optional SSH inspection adds actual filesystem and GPU observations |
| Permanent cleanup | Pro release | Deployment delete | Separate preview/confirmation after retrieval |

Ordinary manually selected marketplace inventory is not exposed by a documented enumeration endpoint. v0.3 reports that surface as undiscovered rather than conflating it with Pro or Elastic.

## Documented client: `autodl_api.py`

`AutoDLClient` uses `https://api.autodl.com` and the raw developer-token `Authorization` header. Credentials resolve lazily for each executed request in this order: explicit constructor value, `AUTODL_TOKEN`, then an optional provider such as the OS keyring. A preview does not resolve a credential.

Business success requires `code == "Success"`. `AutoDLError` exposes a safe structured view:

```text
code
redacted message
request_id
http_status
category
retryable
suggested_action
attempts
```

Categories are `auth`, `permission`, `transient`, `request-shape`, `contract`, and `configuration`. Read-only requests retry only transient transport/408/429/5xx failures with bounded backoff. Mutations always make at most one transport attempt; after a lost response, callers reconcile provider state before another preview.

Pro snapshot/status default to the documented GET-with-JSON form. `get_payload_mode="auto"` changes to query parameters only after an explicit request-shape failure. It does not use payload changes to mask authentication or permission errors.

Secret-bearing Pro snapshots and Elastic container rows are recursively redacted unless an internal caller explicitly sets `reveal_secrets=True`.

## Optional compatibility client: `console_session.py`

The logged-in-console client is intentionally separate and labelled:

```text
contract = undocumented_console_compatibility
enabled = false by default
```

It implements only frontend contracts observed and exercised for Pro recovery:

| Operation | Compatibility route family | Mutation behavior |
|---|---|---|
| List/find Pro instance and SSH row | `/api/v1/instance/pro` or explicit sub-user equivalent | Read |
| Hardware snapshot | `/api/v1/instance/pro/snapshot` | Read |
| Power on/off | Pro frontend lifecycle routes | Local preview unless confirmed |
| Existing system-disk expansion | `/api/v1/order/instance/pro/system_disk/change/preview` and `/api/v1/order/instance/pro/system_disk/change` | Provider preview; apply requires confirmation |

On a stopped instance, `pro-disk-expand --required-free-gib REQUIRED [--current-free-gib CURRENT]`
takes the desired free space on the root filesystem. It subtracts current root
free space to derive the incremental change; it is not the create-time
expansion-from-30-GB value and cannot resize `/root/autodl-tmp`.

It requires a current browser-session Authorization and AppVersion supplied from process environment or the optional OS keyring. No console create or release method is implemented. Route or AppVersion drift returns a compatibility error and a human refresh boundary; the project does not synthesize unknown frontend calls.

`ProControlPlane(mode="auto")` must itself be explicitly selected and must receive an enabled console client. It can delegate supported Pro reads after an auth, permission, request-shape, or contract error. Confirmed power mutations are not resent across control planes; a later console action requires explicit selection and a new preview. Elastic methods continue through the documented Developer API.

## Capability diagnosis and typed inventory

`diagnose_capabilities()` probes wallet and product operations instead of inferring health from token presence or JWT claims. `auth status` names the active credential source and reports when `AUTODL_TOKEN` shadows keyring. Authentication failure can stop the remaining Developer API chain; permission failures remain capability-local because one account may expose Pro but not Enterprise Elastic.

`list_resources()` reads both resource families and returns:

- `kind` and provider resource ID;
- state, region, GPU/count, and timestamps when present;
- Pro/Elastic capability differences;
- deployments and their containers;
- per-surface errors rather than one global empty result.

This inventory is the monitoring source of truth when the web console displays products on separate pages.

Pro rows expose `control_plane_family="pro"` and a separate `observed_via` value (`developer_api` or `console_compatibility`). SSH connection provenance retains the same backend label, so compatibility observations are not attributed to the documented API.

## SSH data-plane boundary

`remote.py` obtains credentials only through:

```text
pro_instance_snapshot(..., reveal_secrets=True)
enterprise_list_containers(..., reveal_secrets=True)
```

It immediately reduces the raw provider response to an in-memory `SSHConnection`. Passwords are absent from its representation and public result. Paramiko is imported only for an executed runtime inspection and can be replaced by a fake session in tests.

The module exposes one fixed inspection workflow, not arbitrary remote command execution. It prefers a local Python/NVML probe and falls back to procfs, `df`, and `nvidia-smi`. Results include actual available bytes/inodes, CPU/RAM/load, and GPU memory/utilization/power/temperature. Network inspection is off by default, including in MCP. When enabled, every declared source needs a built-in or `SOURCE=HTTPS_URL` mapping; each direct/turbo route is credential-free, HTTPS-only, limited to 1 MiB and capped at 30 seconds.

## Price, storage, and lifecycle interpretation

- Wallet and documented Elastic `price` fields use CNY × 1000 conversion.
- Pro snapshot `payg_price` and `origin_pay_price` stay raw because their current documentation does not state a unit.
- Elastic `price_to` constrains accepted base hourly price, not cumulative spend.
- `resource-watch` treats caller-supplied hourly price as per GPU and estimates `elapsed × price × gpu_count`; it emits review alerts and does not stop automatically.
- Provider nominal disk bytes are recorded separately from mounted filesystems. Runtime admission groups the configured system, workspace, cache, and persistent-output paths by actual device, sums each group's byte/inode demand, and uses real available capacity.
- Passing an approved plan to runtime preflight binds GPU count/model and region: Elastic requires its exact selected region, while Pro must lie in the approved `data_center_list`.
- Power-off/stop ends GPU use; disk/file-storage charges can continue. Release/delete remains a separately confirmed action after checkpoint/result recovery.
