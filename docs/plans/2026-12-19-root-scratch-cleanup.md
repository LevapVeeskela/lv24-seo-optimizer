# 2026-12-19 — project-root scratch cleanup

Scope: the 79 directories directly under `C:\0project\lv24-seo-optimizer` before cleanup.
No changes to the installed Desktop application, the Desktop repository, or the docs repository.
No additional paid usage, provider calls, GPU run, or network download.

## Outcome

- 14 directories remain in the project root; 65 were removed from the root:
  - 60 fully deleted (generated caches, virtual environments, unpacked qualification payloads,
    extracted wheel/source/temp trees, downloaded dependency tarballs, duplicate evidence),
  - 2 private recovery snapshots moved intact to the external archive,
  - 3 ACL-restricted test leftovers moved to `C:\0project\_archive\lv24-seo-optimizer-acl-quarantine-20261219`.
- Non-repository root payload dropped from about 2,266.7 MB to 63.3 MB (about 2.16 GB no longer in
  the project root).
- Historical evidence not present in Git was preserved outside the project root at
  `D:\_archive\lv24-seo-optimizer\2026-12-19-root-scratch-cleanup`:
  - `evidence/` — 614 non-bulk files (6.87 MB) with `archived-files.tsv` SHA-256 manifest
    (`ca898bae316bd28b38c411518e9271813a6a8ae47dc1999924e3a72e0862662d`); all 614 hashes re-verified,
  - `private-recovery/` — `recovery-real-018` and `recovery-real-migration-018` (10 files, 33.90 MB),
  - `retained-local-files.tsv` — SHA-256 inventory of the 1,764 retained local files (63.34 MB,
    `07dc7114bd194c9c5452ad18502e192e0267dba6e71b42edb0f559b227e7d158`),
  - `removed-dirs.json` — per-directory removal statistics/errors,
  - `CLEANUP-REPORT.md` — full report.

## Retained root directories and reasons

| Directory | Reason retained |
|---|---|
| `main` | Protected main checkout. |
| `lv24-seo-optimizer-desktop` | Protected Desktop repo; untouched. |
| `lv24-seo-optimizer-docs` | Protected docs repo; untouched. |
| `ideas/agentic-seo` | Reference material under `ideas/` per workspace layout; unique non-generated clone. |
| `independent-seo-018` | Local CC BY-SA corpus texts/attribution explicitly required by `docs/research/2026-12-10-final-018/independent-retrieval.json` and `docs/research/2026-12-10-real-ann-seo/reproduce.py.txt`. |
| `w4-ann-1024-corpus` | Predecessor frozen local corpus required by `docs/research/2026-12-11-ann-1024/README.md` and `protocol-v2.json`. |
| `w4-ann-1024-checkpoints` | Predecessor two-batch checkpoint directory required by the same README. |
| `w4-ann-1024-v2-corpus` | Frozen local 1024-pair corpus; original licensed texts/attribution remain local by design. |
| `w4-ann-1024-checkpoints-v2` | Full original local checkpoint/ranking/log artifacts required to verify the W4 result/resume. |
| `w4-ann-1024-result` | Original interrupted CPU-scoring `server.log` bound by the research scoring-interruption record. |
| `w4-real-ann-corpus` | Original 77-pair local corpus needed by the frozen extension protocol. |
| `w4-real-ann-extended-corpus` | Final 192-pair local corpus with raw texts/attribution for the frozen W4 benchmark. |
| `w4-real-ann-extended-result` | Local raw W4 result (`result.json` LF-normalized hash equals committed `docs/research/2026-12-10-real-ann-scale/result.json`) plus `server.log`. |
| `playwright-render-smoke-018` | Sibling fallback path referenced by Desktop QA harness `scripts/qa/ui-harness.mjs` and `docs/qa/README.md`. Existing `node_modules` already absent; metadata/smoke/result retained without touching Desktop. |

## Verification

- Root contains exactly the 14 retained directories listed above.
- 614 archived files re-read with 0 SHA-256 mismatches; private snapshots present with 8 + 2 files.
- Staged Desktop 0.10.0 binaries matched local receipts/adjacent checksums and are superseded by
  published Desktop 0.11.0 (public `v0.10.0` release remains available for rollback).
- No temporary Git worktrees remain in `main`, desktop, or docs; Desktop/docs repos untouched.
