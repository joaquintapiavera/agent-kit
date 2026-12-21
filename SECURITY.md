# Security policy

## Supported versions

| Version | Status |
| --- | --- |
| 0.5.1 | Current release |
| Earlier local versions | Upgrade to the current release |

## Scope and boundaries

Agent Kit runs locally on Windows under the user's account. Its native stdio MCP broker and lifecycle hooks inherit the permissions granted by the local operating system and Antigravity. The command guard is a pattern-based, fail-open layer. Antigravity's terminal sandbox, permission review and workspace trust remain the primary controls.

Desktop input uses fresh inspected snapshots and verified window targets. Press physical **Esc** to stop an active desktop interaction. App launches are restricted to supported resolutions, and actions involving credentials, payments, destructive changes, account security or public submissions require manual interaction or explicit approval as appropriate.

## Secrets and local artifacts

- Keep tokens, credentials, private keys, environment files, browser session data and OAuth material outside the repository.
- Do not read authentication cookies or password manager data as part of browser automation.
- Treat terminal output, desktop captures, generated documents, backup profiles and local runtime state as potentially sensitive.
- The post-tool hook saves full command output under `%TEMP%\agent-kit-logs\`. Review or redact logs before sharing them.
- The installer backs up the local Antigravity profile and verifies configuration fingerprints. Backups can contain private data and should remain local.
- Only share minimal, sanitized reproduction information. Scan the intended Git changes before publishing.

## Report a vulnerability

Use GitHub's private vulnerability reporting feature for this repository when available. If private reporting is unavailable, contact the repository maintainer privately before disclosing details. For a public issue that requests contact, omit exploit details and sensitive data.

Include the affected version, Windows and Antigravity versions, a minimal reproduction with dummy data, observed behavior, expected behavior, and the potential impact. Sanitize logs, screenshots, file paths, tokens and account identifiers. Avoid posting credentials or a working exploit in public.

Ordinary usability or compatibility issues can be reported through GitHub Issues with a sanitized reproduction.
