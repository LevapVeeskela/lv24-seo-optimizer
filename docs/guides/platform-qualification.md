# Stable platform qualification (development)

This is a release-readiness checklist, not a declaration of 1.0.
Run against exact candidate commit and preserve evidence. Green source
tests are necessary but not a release or deployment authorization.

| Gate | Current evidence / remaining work |
|---|---|
| Locked build, CLI/MCP contract, CI platform matrix | Exact-head CI required for every code PR; verify wheel/sdist and npm contract against candidate release. |
| SQLite migration and restore | Schema 13 additive migration tested; receipt history and idempotent replay survive isolated backup/restore. Real workspace backup/restore rehearsal remains required before deployment. |
| Concurrent issue resolution | Two and four processes race the same confirmed plan; exactly one apply, others replay. |
| Crash injection | Abrupt child-process exit after issue UPDATE, task UPDATE, receipt INSERT and COMMIT. Precommit rollback, postcommit durable receipt under normal process loss; integrity check and retry verified. Not power-loss/filesystem failure testing. |
| Knowledge graph/FTS | Bounded synthetic graph diagnostic retained separately; source verification and cap omissions tested. No site-scale throughput claim. |
| Semantic quality and local model | Labelled lexical diagnostic and adversarial mock adapter tests exist. Actual selected embeddings/chat runtime compatibility, independent relevance labels and ranking quality remain open. |
| Provider safety | Existing offline contract/replay suites; additional adversarial SSRF, timeout and quota checks and controlled live smoke remain separate. |
| Scalability | [Offline 100/1k/10k/100k URL crawl diagnostic](../research/2026-12-07-crawler-scale/README.md) recorded wall time, peak RSS, DB size, mock request rate, coverage and integrity; paired sitemap merge measured. [Mock wait cancellation diagnostic](../research/2026-12-07-crawl-cancellation/README.md) recorded cooperative response latency. Real networking, end-to-end cancellation, repeated controlled load and adverse payloads remain open. |
| Desktop and release | Coordinated pinned engine/desktop update, platform installers/updater, rollback, restore and release artifact smoke remain deferred. No publish/deploy here. |

## Process-loss and concurrency regression

The tests use disposable workspaces and actual subprocesses. Workers
wait on a shared gate before racing the same plan. All processes have
bounded waits and cleanup. Crash injection subclasses only the child
SQLite connection and calls os._exit(73) at selected transaction
boundaries, bypassing normal cleanup. It does not kill a live engine,
modify production data or simulate disk/power failure. Check exact
issue/task states, receipt count, integrity and replay after reopening.

Run locally:

```bash
python -m pytest -q tests/unit/test_finding_resolution.py tests/unit/test_backup_restore.py
```

Record full suite, platform matrix and artifact smoke separately.
Keep test evidence and any negative outcomes in the repository.
Do not infer production readiness from a synthetic pass.
