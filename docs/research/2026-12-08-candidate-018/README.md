# Candidate 0.18.0 qualification (2026-12-08)

Engine 32c9a63 merged without tree changes as 7733f19. Exact-head CI 48038345543 and main CI 48080613260 passed 10/10 jobs. Build-only release workflow 48038351461 passed; publication was skipped. See qualification.json.

## CPU scaling

The retained crawler diagnostic uses mock HTTP, real crawler and SQLite, installed local wheel 0.18.0 and Python 3.13.12. The 10k and 100k raw observations are in cpu-scale.json. Coverage 100%, no truncation, integrity OK. Separate 1k observation: 1.2378 s, 809.5 mock requests/s, peak RSS 67,629,056 bytes (raw log not retained). These are single observations, not controlled comparative performance or live throughput. Previous baseline used Python 3.12.10.

## Windows sidecar and recovery

CI-qualified wheel built into Windows sidecar. See sidecar-build.json. Recovery used the synthetic 100k crawler database copied into a disposable workspace. All 27 table fingerprints matched, including 100k pages, 400k issues and 13 migration ledger rows. Source and archive hashes unchanged. SQLite quick_check and foreign_key_check passed. See recovery.json. recovery.py.txt accepts the scratch parent directory and expects the named crawler output and sidecar directories. It refuses to overwrite existing recovery output. This is not a real workspace or schema upgrade test.

## Desktop

Desktop 02eefb3 built in an isolated worktree with engine 0.18.0 and createUpdaterArtifacts=false. Frontend, optimized Rust shell and NSIS packaging passed. See windows-build.json. No installation, signing, updater, publication or production pin changes. Real workspace recovery, local model evaluation and installer/updater runtime qualification remain open.

## Local model compatibility follow-up

The stock Vulkan runtime timed out under the existing adapter read limit. The stock v1.1.1 CUDA runtime with Gemma 4 E2B IT Q4_K_M and reasoning disabled completed inference but returned fenced JSON; the strict adapter correctly rejected it. Requesting response_format=json_object resolved this without relaxing output validation. One synthetic full review fixture then passed with exactly one model call, no external tools, no writes and unchanged SQLite bytes. See local-model-json-mode.json. Runtimes that reject JSON mode fail closed; no fallback is added. This is compatibility evidence, not independent relevance evaluation or a qualification of the previously built wheel. Real workspace backup/restore was separately verified on a read-only isolated snapshot; no private workspace artifacts are retained in this repository.

## Packaged JSON-mode follow-up (2026-12-09)

CI-qualified wheel at 5d41a9b (run 48151035088) rebuilt into Windows sidecar using Desktop local-wheel support. The exact executable passed version/hash verification, all 15 frozen CLI contract tests (24.02 s), three exported skills, and MCP stdio initialization plus the exact 13-tool inventory. The PyInstaller missing hidden-import diagnostic for mcp.server.mcpserver did not prevent MCP initialization or listing; tool invocation coverage was not exercised. A synthetic full local-review action-plan through the packaged executable and stock CUDA Gemma 4 E2B passed strict validation with one model call, zero writes and unchanged database bytes. See sidecar-json-mode-*.json. This is not a signed installer or model-quality qualification.

Backend main 6a437e1 passed CI 48154088517 and release dry run 48154148666. Both revised release digest gates passed against actual 5d41a9b artifacts with Python optimization enabled. No publication.

The earlier NSIS installer was independently extracted (835 files); its engine hash and version matched the earlier qualified sidecar. The extracted Desktop executable differed from the portable shell only in the three-byte Tauri bundle type marker (UNK to NSS). This does not test installation or updater execution. An isolated read-only snapshot of the configured workspace passed backup/restore and subsequent schema 5 to 13 migration on a further copy, with all old application-table fingerprints and ledger prefix preserved; repeat migration no-op and integrity checks passed. Private data and per-table fingerprints remain local.

## Windows and Linux packaging follow-up

Desktop 1184229 (Tauri 2.13 dependency integration) built Windows NSIS successfully with the JSON-mode candidate sidecar. Independent NSIS extraction yielded 835 files; the engine hash/version matched the qualified executable. Portable packaging using the explicit qualification-only guard at Desktop 756273e produced a ZIP with 922 entries, verified CRC/hash, an extracted engine version smoke, qualification metadata and a warning in README. The NSIS shell differs from the portable shell only in the three-byte Tauri bundle type marker. See windows-json-package.json. No install or signed updater execution.

Ubuntu 24.04.4 LTS x86_64 under WSL2 installed the exact CI-qualified 5d41a9b wheel in a separate Python 3.12.3 environment using uv 0.12.12 bootstrapped from its official PyPI wheel and hash-checked. All runtime dependencies were installed from the locked hashed requirements; pip check passed (40 packages). The installed wheel passed all 15 CLI contracts (11.78 s), MCP stdio initialization and exact 13-tool inventory, and three skill exports. A Linux PyInstaller 6.22.3 sidecar built from that same wheel passed version, size and digest checks, all 15 CLI contracts (9.86 s), MCP initialization and exact inventory, and skill export. See linux-json-sidecar-*.json. Initial setup attempts encountered missing ensurepip, transient /tmp and test-runner metadata; the completed runs used persistent isolated environments. This does not claim native Linux desktop installation, signed updates or real provider writes.

## Local review priority diagnostic

Forty-eight synthetic randomized catalogues, 12 each of 3, 5, 10 and 20 actions, seed 20261210. Each used the real local review selector with stock CUDA llama.cpp v1.1.1, Gemma 4 E2B IT Q4_K_M, reasoning off, strict JSON mode. All 48 returned valid selections; 45/48 chose the highest-priority kind first, 43/48 ordered selected kinds monotonically, mean highest-priority recall 0.93125, mean selected fraction 0.40069; median 0.230 s, maximum 0.593 s. The deterministic sort on PRIORITY is an exact oracle for these policy labels and scores 48/48 on both order metrics. No improvement over that baseline is established. The adapter exposes only kind and number, not site-specific evidence; this is policy-concordance/compatibility evidence, not independent relevance or real SEO outcome evaluation. Keep deterministic planning as the default. The script accepts a new report path and requires a separately started trusted local runtime on port 18089, alias seo-qual-gemma. No provider writes or site data.

## Linux desktop and updater follow-up

Desktop 1184229 built an optimized Linux shell and unsigned DEB with the qualified Linux JSON-mode sidecar in Ubuntu 24.04.4 WSL2. Initial npm network reset and missing offline Cargo dependencies were resolved without changing either lockfile: the frontend was reused from the exact same Desktop commit, Tauri CLI 2.13.0 wrapper and Linux native package were fetched with SHA-512 verification against package-lock, and Cargo built with locked resolution. The genuine Tauri bundler produced the 49,948,150-byte DEB. Independently extracted payload matched the qualified engine hash and version. The extracted shell opened a 1180x700 window under Xvfb/D-Bus with bubblewrap network and home isolation. See linux-json-desktop-deb.json. No system installation, GUI interaction, or signed updater install; FUSE/portal warnings in the sandbox remain a limitation.

Desktop PR 38 adds an RAII update-attempt guard to release the gate on preparation failure or dropped future; two Windows optimized Rust regressions passed. Two more integration tests (commit ba06614) use the actual pinned tauri-plugin-updater 2.14.1 and production signed-version setting with public throwaway fixture keys: valid payload verifies, changed payload, mismatched manifest version and missing signed version are rejected, invalid installs fail. No production keys or valid installer executed. Full cross-platform CI remains required before integration. Actual Windows install/upgrade/uninstall needs an isolated Windows VM, which was not accessible; signed positive update/install/rollback and native platform runtime qualification remain open.
