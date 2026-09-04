# Security policy

## Supported version

Security fixes are applied to the latest release on `main`.

## Credentials

Use `AUTODL_TOKEN` in the process environment or `autodl-pilot auth login` to
place it in the operating-system keyring. Do not put developer tokens, console
session Authorization values, instance passwords, Jupyter tokens, or signed
service URLs in configuration files, command-line arguments, logs, issues, or
commits. The client redacts known credential fields in API results by default;
SSH inspection consumes passwords only in memory.

The optional console compatibility control plane uses undocumented frontend
routes and must be enabled explicitly. Store its short-lived session values with
`auth console-login`, refresh them through a human login when rejected, and do
not treat them as Developer API tokens.

## Reporting

Report a credential exposure or a way to bypass the mutation preview privately through GitHub's security advisory form for this repository. Revoke an exposed AutoDL token before reporting it.

Please use regular issues for non-sensitive API drift and scheduling bugs.
