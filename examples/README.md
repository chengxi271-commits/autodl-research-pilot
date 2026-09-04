# Examples

## API-first Enterprise Elastic

`elastic.project.toml` describes the research contract. Its runtime table fixes
the audition/full phase and uses `product_default` when the same workload is
being compared across products. Capacity separates system, workspace, cache,
persistent and headroom demand; concrete storage paths decide which filesystem
pays each demand. Network observations are regional, and
`primary_download_source` names the source whose bandwidth drives transfer ETA.
`elastic.catalog.toml` combines the deployment template with workload-specific
GPU evidence and a hard hourly ceiling for each profile. Set `image_source` to
`private` for an account image or `public` for a UUID copied from AutoDL's API
appendix. Replace every illustrative value first, then:

```powershell
autodl-pilot workload-inspect --project examples/elastic.project.toml
autodl-pilot discover --catalog examples/elastic.catalog.toml
autodl-pilot live-plan --project examples/elastic.project.toml --catalog examples/elastic.catalog.toml --output elastic.plan.json
autodl-pilot apply-live-plan --plan elastic.plan.json
```

`workload-inspect` is local. `discover` and `live-plan` make read-only official
API calls. `apply-live-plan` is a local request preview; only the same command
with `--confirm` can create a deployment.
The example performance factors and price ceilings are not current market data.
When more than one region is allowed, each `(GPU profile, region)` is scored as a
separate candidate and the payload contains only the selected prepared region.
Use `region_overrides` in the catalog for measured regional setup, transfer, or
price differences.

This batch contract can fit both Pro and Elastic. `workload-inspect` therefore
does not pick Elastic by default. Build a Pro/local plan from current quotes
under the same project contract, then compare the source plans:

```powershell
autodl-pilot plan --project examples/elastic.project.toml --offers CURRENT_OFFERS.toml --output pro.plan.json
autodl-pilot portfolio-plan --plan pro.plan.json --plan elastic.plan.json --profile balanced --output portfolio.json
```

When building the Pro source plan, the scheduler raises any smaller
offer-level `transfer_hours` to the slowest measured primary-source ETA among
the allowed data centers before it checks the deadline or budget.

Follow `portfolio.json.next_action` and preview only the selected source plan.
For Elastic, `product_default` resolves to `embedded_preflight`: the catalog's
`preflight_cmd` is joined as `preflight_cmd && cmd`, so mounts, capacity and the
runtime contract are checked inside the container before the full command.

After allocation, compare the declared capacity with the actual filesystem and
sample runtime metrics over SSH:

```powershell
autodl-pilot runtime-preflight elastic DEPLOYMENT_UUID `
  --container-uuid CONTAINER_UUID `
  --project examples/elastic.project.toml `
  --plan elastic.plan.json `
  --network
```

The approved plan binds the exact Elastic region/GPU. Network preflight checks
every declared source; add a repeatable
`--network-source-url SOURCE=HTTPS_URL` for any source without a built-in probe.
Only `primary_download_source` supplies the measured rate used for ETA.

For large HTTP objects that support Range requests, include the installed
`autodl-resumable-http` command in the worker environment and use its
identity-bound, validated chunks instead of restarting a multi-gigabyte
download after every disconnect. A resumable non-empty object needs a strong
ETag/Last-Modified or an authoritative `--sha256`; changed identity refuses old
chunks.

## Offline scheduler

The project and offers are local fixtures. They demonstrate the workflow without an AutoDL token or network request.

```powershell
autodl-pilot plan `
  --project examples/project.toml `
  --offers examples/offers.toml `
  --profile balanced `
  --output example.plan.json
```

`workload-inspect` recommends Pro for this fixture because it requests an
interactive, restartable Jupyter workflow. It maps workspace, cache and output
demand from their configured paths, adds the system-side demand and headroom,
then derives the Pro create-time system-disk expansion. The example does not
hard-code `expand_system_disk_by_gb`.

Inspect `selected`, `pareto_frontier`, `rejected_candidates`, and `admission`. The local 16 GB GPU is rejected because the fixture requires 24 GB per GPU. Every rental price says `illustrative_fixture`; replace these values before approving a paid action.

Preview the selected AutoDL create request without executing it:

```powershell
autodl-pilot apply-plan --plan example.plan.json
```

`--confirm` is necessary but not sufficient: this fixture remains blocked because
`quote_is_current=false`. Replace it with account-specific current quotes and
deployment fields, regenerate the plan, verify `execution_ready=true`, preview,
and obtain human approval before confirming.
