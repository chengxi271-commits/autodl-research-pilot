# Changelog

All notable changes are recorded here.

## 0.3.0 - 2026-09-04

- Added workload admission for interactive/batch product choice, Pro system-disk
  expansion, Elastic's fixed local-disk limit, persistent storage, regions,
  download volume, and network auditions.
- Added cross-product portfolio planning with economy, balanced, time, and
  custom policies; an expensive hourly GPU can win when it reduces total cost
  or completion time.
- Split Elastic candidates by GPU and region so the selected deployment stays
  with the prepared data and measured transport path.
- Added typed API failures, bounded retries for reads, request-shape fallback for
  Pro GET endpoints, mutation reconciliation, optional OS-keyring credentials,
  and explicit reporting when an environment token shadows the keyring.
- Added an explicitly enabled logged-in-console compatibility path for existing
  Pro observation and lifecycle operations when the Developer API authorization
  path fails; it remains separate from the documented API.
- Added unified Pro/Elastic inventory, normalized Pro usage and disk metrics,
  bounded resource watching, non-secret run receipts, individual Elastic
  container stop, and one-shot SSH runtime preflight.
- Bound runtime preflight to the approved workload, product, GPU, and region;
  Pro uses a manual post-allocation gate while Elastic embeds its gate before the
  foreground command. Pro data-disk demand is verified with post-create `df`.
- Floored Pro offer transfer estimates at the slowest measured primary-source
  ETA across allowed data centers before deadline, budget, and profile scoring.
- Added per-source, command-scoped direct-versus-network-turbo probes, a primary
  bulk-source/region binding for transfer estimates, private-source URL
  overrides, and a resumable range-validated downloader for large assets.

## 0.2.0 - 2026-08-28

- Added an API-first Enterprise Elastic workflow: live wallet, deployment,
  private-image, and price-filtered stock discovery feed the scheduler directly.
- Added price-bounded single-GPU `Container` plans, local request previews, and
  confirmation-time wallet, duplicate-name, image, full-inventory, contract,
  and deadline checks.
- Added Elastic deployment/image/container/event reads plus create, stop, and delete
  operations across the API client, CLI, and MCP server.
- Added preview-first Pro system-disk image saving.
- Expanded the Codex Skill with official AutoDL guidance for GPU/CPU/RAM choice,
  bottleneck diagnosis, images, storage, foreground commands, checkpoints, and
  Pro versus Elastic lifecycle behavior.
- Preserved undocumented Pro snapshot price units as raw fields.

## 0.1.0 - 2026-08-27

- First public release.
- Evidence-aware local/existing/rent scheduler with economy, balanced, time, and custom policies.
- Preview-first AutoDL Pro API controls and optional enterprise GPU-stock query.
- Codex Skill, MCP server, CLI, examples, and mock contract tests.
