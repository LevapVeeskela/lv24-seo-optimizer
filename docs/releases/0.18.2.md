# 0.18.2 - CPU-only isolated replay hardening

Status: patch candidate; not published. Based on immutable 0.18.1 and merged PR #166 (`b93d0cd80f2ea19c5063294f3733b833e9019b6c`).

## Changes

- Isolated Chromium replay now launches with explicit immutable CPU-only flags `--disable-gpu` and `--disable-gpu-compositing`; the existing supervisor sandbox stays unchanged (no network/PID/IPC/UTS sharing, dropped capabilities, clear environment, cgroup limits, 25-second deadline, exact-scope cleanup).
- Strict device inventory qualification requires the exact 14 minimal `/dev` names and rejects malformed, duplicate, missing or accelerator lines. A bounded offline synthetic WSL replay from exact head `fd14ca9b326b7c2d89f071a1fce70988804428b3` passed two captures with zero parent HTTP requests, strict exit 5, all refusal cases, zero residual scopes and live sandbox `/proc` observations of the minimal device namespace; the observed main Chromium process carried both CPU-only flags. This is WSL-only synthetic evidence, not public-site rendering, default activation or independent security qualification.
- Replay worker validation now requires exact response keys, canonical MIME/cache/nosniff/CSP header values and canonical ASCII JSON wire frames within bounds; negative controls cover malformed/duplicate/truncated/oversized frames and headers. Node probes run in CI.
- SQLite schema stays 17; CLI, MCP tools, provider quotas, write gates and automatic network behavior are unchanged.

## Compatibility and qualification

No new database migration, MCP tool, provider quota or automatic action. Existing explicit trusted-runtime replay remains partial and opt-in. Published 0.18.1 artifacts and tag `v0.18.1` do not contain PR #166; public Desktop 0.10.0 bundles engine 0.18.0 and does not contain this patch. Publish only after exact candidate CI and installed distribution qualification pass; never rewrite existing tags.
