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
