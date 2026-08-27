# Example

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
