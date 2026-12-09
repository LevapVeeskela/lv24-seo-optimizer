# Stable platform qualification (development)

This is a release-readiness checklist, not a declaration of 1.0.
Run against exact candidate commit and preserve evidence. Green source
tests are necessary but not a release or deployment authorization.

| Gate | Current evidence / remaining work |
|---|---|
| Locked build, CLI/MCP contract, CI platform matrix | Exact-head CI required for every code PR; Automated wheel/sdist/npm gate now runs against installed artifacts; [Windows intermediate evidence](../research/2026-12-07-distribution-upgrade/README.md). Repeat on the actual release candidate. |
| SQLite migration and restore | Schema 13 additive migration tested; receipt history and idempotent replay survive isolated backup/restore. Exact source-tag schema-12 -> 13 [synthetic upgrade/restore rehearsal](../research/2026-12-07-distribution-upgrade/README.md) preserved old row fingerprints. Isolated real-workspace backup/restore and schema 5 -> 13 migration passed; see [candidate evidence](../research/2026-12-08-candidate-018/README.md). Production restoration/cutover remains separate. |
| Concurrent issue resolution | Two and four processes race the same confirmed plan; exactly one apply, others replay. |
| Crash injection | Abrupt child-process exit after issue UPDATE, task UPDATE, receipt INSERT and COMMIT. Precommit rollback, postcommit durable receipt under normal process loss; integrity check and retry verified. Not power-loss/filesystem failure testing. |
| Knowledge graph/FTS | Bounded synthetic graph diagnostic retained separately; source verification and cap omissions tested. No site-scale throughput claim. |
| Semantic quality and local model | Labelled lexical diagnostic and adversarial mock adapter tests exist. Chat runtime compatibility and synthetic priority policy concordance verified; [candidate evidence](../research/2026-12-08-candidate-018/README.md). Actual Qwen3 embedding runtime and frozen-corpus comparison passed; [retrieval evidence](../research/2026-12-07-retrieval-baseline/README.md). Independently labelled relevance and real ranking quality remain open. |
| Provider safety | Existing offline contract/replay suites; additional adversarial SSRF, timeout and quota checks and controlled live smoke remain separate. |
| Scalability | [Offline 100/1k/10k/100k URL crawl diagnostic](../research/2026-12-07-crawler-scale/README.md) recorded wall time, peak RSS, DB size, mock request rate, coverage and integrity; paired sitemap merge measured. [Mock wait cancellation diagnostic](../research/2026-12-07-crawl-cancellation/README.md) recorded cooperative response latency. Real networking, end-to-end cancellation, repeated controlled load and adverse payloads remain open. |
| Desktop and release | Windows NSIS/portable and Linux wheel/frozen sidecar artifact smoke passed; [candidate evidence](../research/2026-12-08-candidate-018/README.md). Coordinated pin update, signed updater installation/rollback, native platform installer runtime and remaining platform qualification are separate gates. No publish/deploy here. |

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

## Installed distribution gate

On a clean committed source tree, with Node and uv installed:

```bash
uv sync --locked --extra dev
uv run --locked python scripts/qualify_distributions.py --output ../dist-qualification
```

Add `--offline` if the Python runtime and build dependencies are already cached.
Use `--dist PATH` to qualify an existing wheel/sdist pair, as in release CI.
The new output directory must be outside the checkout. The script installs
each distribution separately with hash-checked runtime requirements exported
from uv.lock, runs the frozen CLI contracts, tests packaged resources and
SQLite, initializes a real isolated MCP stdio process, and checks tool names
against the registry. It packs/installs npm locally and checks launcher version
and error exit through the installed wheel. It records source SHA, versions,
artifact hashes and observed results in qualification.json only after all
checks pass. No provider calls, publication or workspace deployment.

The wheel/sdist verified by release CI are the downloaded build artifacts.
The npm publication job consumes the tested tarball rather than repacking.
Python and npm publish jobs check the source SHA, tag version and artifact
size/SHA-256 from the qualification report before publication. npm qualification
stages only the expected tracked regular files and uses fresh npm configuration
and cache with offline mode. This
gate does not attest arbitrary externally supplied artifacts to a commit or
promise reproducible bit-identical archives (build backend resolution is
separate from the locked runtime set). Desktop and live-provider qualification
remain independent gates.
