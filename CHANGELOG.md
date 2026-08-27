# Changelog

All notable changes are recorded here.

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
