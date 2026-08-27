# Examples

## API-first Enterprise Elastic

`elastic.project.toml` describes the research contract. `elastic.catalog.toml`
combines the deployment template with workload-specific GPU evidence and a hard
hourly ceiling for each profile. Set `image_source` to `private` for an account
image or `public` for a UUID copied from AutoDL's API appendix. Replace every
illustrative value first, then:

```powershell
autodl-pilot discover --catalog examples/elastic.catalog.toml
autodl-pilot live-plan --project examples/elastic.project.toml --catalog examples/elastic.catalog.toml --output elastic.plan.json
autodl-pilot apply-live-plan --plan elastic.plan.json
```

The first two commands make read-only official API calls. The third is a local
request preview; only the same command with `--confirm` can create a deployment.
The example performance factors and price ceilings are not current market data.

## Offline scheduler

The project and offers are local fixtures. They demonstrate the workflow without an AutoDL token or network request.

```powershell
autodl-pilot plan `
  --project examples/project.toml `
  --offers examples/offers.toml `
  --profile balanced `
  --output example.plan.json
```

Inspect `selected`, `pareto_frontier`, `rejected_candidates`, and `admission`. The local 16 GB GPU is rejected because the fixture requires 24 GB per GPU. Every rental price says `illustrative_fixture`; replace these values before approving a paid action.

Preview the selected AutoDL create request without executing it:

```powershell
autodl-pilot apply-plan --plan example.plan.json
```

`--confirm` is necessary but not sufficient: this fixture remains blocked because
`quote_is_current=false`. Replace it with account-specific current quotes and
deployment fields, regenerate the plan, verify `execution_ready=true`, preview,
and obtain human approval before confirming.
