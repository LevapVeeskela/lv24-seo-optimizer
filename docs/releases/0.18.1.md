# 0.18.1 - Isolated replay readiness hardening

Status: patch candidate; not published. Based on immutable 0.18.0 and subsequent reviewed fixes #160 and #161.

## Changes

- Require exact positive-decimal Linux network and PID namespace identifiers in the readiness frame before scope verification and acknowledgement. Retain kernel scope verification and fail closed; worker-reported identity alone is not attestation.
- Regression coverage for malformed readiness, missing approved document, trailing IPC bytes and nonzero worker exit.
- The npm workflow uses an explicit local tarball path and supports a verified retry of an immutable qualified release artifact.

## Compatibility and qualification

No new database migration (schema 17), MCP tools, provider quotas, network defaults or automatic actions. Existing explicit trusted-runtime replay remains partial and opt-in. Synthetic WSL Chromium 159.0.8154.6 on main dcb0293 after #161 produced three identical 158-byte DOM digests, rejected an unapproved script and infinite JavaScript, enforced a shortened 3-second deadline, and left zero replay scopes. That is not a native Linux distribution, Windows, macOS, or independent sandbox security qualification.

Publish only after exact candidate CI and installed distribution qualification pass. Do not change the existing 0.18.0 tag. Desktop 0.10.0 is separately pinned and qualified; do not imply it bundles this patch until its own pin and release are updated.
