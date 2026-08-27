# Security policy

## Supported version

Security fixes are applied to the latest release on `main`.

## Credentials

Use `AUTODL_TOKEN` in the process environment. Do not put tokens, instance passwords, Jupyter tokens, or signed service URLs in configuration files, command-line arguments, logs, issues, or commits. The client redacts known credential fields in API results by default.

## Reporting

Report a credential exposure or a way to bypass the mutation preview privately through GitHub's security advisory form for this repository. Revoke an exposed AutoDL token before reporting it.

Please use regular issues for non-sensitive API drift and scheduling bugs.
