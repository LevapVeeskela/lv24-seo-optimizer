# 2026-12-19 — backend operational leftovers

Scope: the stale `lv24-seo-indexing` Windows scheduled task and the 11 retained
non-repository directories under `C:\0project\lv24-seo-optimizer`. No changes to the
Desktop repository or installed Desktop application, the docs repository, or the
backend source. No additional paid usage, provider API calls, model calls or task
execution. Follows the earlier root cleanup in `2026-12-19-root-scratch-cleanup.md`.

## Scheduled task `lv24-seo-indexing`

### Evidence before repair

- Task `\lv24-seo-indexing` was `Ready`, daily at 04:00 with
  `StartBoundary=2026-11-19T04:00:00+03:00`, action `wscript.exe //B //Nologo
  C:\Users\Veeskela\.config\lv24-seo\schedule\lv24-seo-indexing.vbs`, working directory
  `C:\0project\lv24\seo`. `LastRunTime=2026-12-19 04:00:01`, `LastTaskResult=1`.
- The generated directory `C:\Users\Veeskela\.config\lv24-seo` did not exist, so both the
  XML and the hidden VBS launcher were missing while the Task Scheduler registration
  remained. `lv24-seo schedule status` reported `state=outdated` with missing XML and launcher.
- Intended behaviour is backed by the repository, config and history:
  - `docs/scheduling.md` defines `lv24-seo-indexing` as `0 4 * * *` running
    `lv24-seo indexing run --allow-write --config <absolute path> --json`, with the write
    secret only in the scheduler environment; engine 0.14.1+ uses the hidden WScript launcher.
  - `C:\0project\lv24\seo\seo.toml` has `[indexing] enabled = true` with providers
    `bing`, `yandex`, `indexnow`, `gsc`; the user environment contains
    `LV24_SEO_WRITE_SECRET` (value not read or written to disk by this work).
  - The workspace database `C:\0project\lv24\seo\data\seo.sqlite3` is schema 17 and holds
    37 indexing runs from 2026-11-17 through 2026-11-24; the last run (id 37, IndexNow)
    finished `2026-11-24T01:02:44+00:00`. No retirement signal was found. Repair was
    therefore supported; retirement was not chosen.

### Backup and repair

Rollback evidence was written outside the repository to
`D:\_archive\lv24-seo-optimizer\2026-12-19-backend-leftovers\`:
`lv24-seo-indexing.task-backup.xml`, `before-state.json`, `install-result.json`,
`status-after.json`, `after-state.json` and `independent-seo-018.cleanup.json`.

Ran with installed engine 0.18.2:

```powershell
lv24-seo schedule install --kind indexing --config C:\0project\lv24\seo\seo.toml --allow-write --json
```

This recreated `C:\Users\Veeskela\.config\lv24-seo\schedule\lv24-seo-indexing.xml` and
`lv24-seo-indexing.vbs` and re-registered the task. The generated launcher runs
`C:\Users\Veeskela\.local\bin\lv24-seo.EXE indexing run --allow-write --config
C:\0project\lv24\seo\seo.toml --json` hidden and forwards its exit code; neither
generated file contains the write secret value. The config SHA-256 remained
`5770e718cfd18f88b89ba1cf2423b5e585c830afea5c1135a95985f6141578f0`.

### Verification and no unintended writes

- `lv24-seo schedule status --kind indexing --config C:\0project\lv24\seo\seo.toml --json`
  reports `state=installed`, `matches=true`, all three artifacts (`task`, `xml`, `vbs`) present and matching.
- Task is `Ready`, principal `Veeskela` (`Interactive`, `Limited`), daily 04:00, next run
  `2026-12-20 04:00:00`. The task was not executed during repair: `LastRunTime` stayed
  `2026-12-19 04:00:01` and `LastTaskResult` stayed `1` from the pre-repair failure.
- No indexing write occurred: database SHA-256 stayed
  `d7c44169ebdd4829283d87f32824d7cae0ca2e98197634ddb4530604d5176d2c`, size stayed
  `11874304` bytes and mtime unchanged. `indexing_runs=37` (max id 37), `indexing_state=20558`,
  `quota_usage=17`; all write-attempt/reconciliation/recovery tables remain 0; WAL is 0 bytes.
  The next scheduled 04:00 run is the intended opt-in automation, not an unintended write.

### Rollback

- Restore the old task XML (note: it again points to the missing VBS and will fail):
  `schtasks /Create /XML "D:\_archive\lv24-seo-optimizer\2026-12-19-backend-leftovers\lv24-seo-indexing.task-backup.xml" /TN lv24-seo-indexing /F`.
- Retire instead: `lv24-seo schedule uninstall --kind indexing --config C:\0project\lv24\seo\seo.toml --allow-write`.

## Review of the 11 retained research directories

Every directory was inventoried for scratch, hidden/cache artifacts and byte identity.
All retained files are evidence or inputs pinned by the research records; no cache,
virtualenv, `node_modules` or temp directory exists in them.

| Directory | Files / bytes after review | Evidence verified | Decision |
|---|---:|---|---|
| `ideas` | 440 / 5,602,953 | Clean detached upstream `agentic-seo` clone at `0762980`; `docs/plans/2026-12-06-agentic-seo-adoption.md` keeps it under `ideas/`. | Retain untouched. |
| `independent-seo-018` | 2 / 74,230 | `manifest.json` SHA-256 `87eff9d2…6d23` pinned by `reproduce.py.txt`; `provenance.json` carries CC BY-SA attribution. | Removed `result-retry.json` only. |
| `playwright-render-smoke-018` | 4 / 9,126 | `smoke.mjs`, `result.json`, `package.json` and lock define the synthetic render-isolation smoke; Desktop QA `docs/qa/README.md` references the sibling `node_modules` fallback path (already absent). | Retain; no install. |
| `w4-ann-1024-checkpoints` | 4 / 357,604 | `identity.json` `ed979a8f…b838`; batches `9b088c81…2635` and `409bc481…9659`; server log `d39217b2…8fa` — all match `transport-amendment.json` / `verified-result.json`. Exactly two batches are required by `reproduce-resumable-v2.py.txt`. | Retain. |
| `w4-ann-1024-checkpoints-v2` | 1,298 / 55,772,079 | 256 batch + 1,024 rank files canonical inventory SHA-256 `dd666ff2…ef31` matches `verified-result.json`; `result.json` `2b513d9c…35f` matches; identity and 16 session logs retained per README interruption rule. | Retain. |
| `w4-ann-1024-corpus` | 3 / 465,715 | Manifest `1642e88a…9c39` matches `corpus-identity.json` `initial_manifest_sha256`; provenance records the combined-tag failure/predecessor role. | Retain. |
| `w4-ann-1024-result` | 1 / 174,842 | `server.log` SHA-256 `1d7c59c2…b488` matches `scoring-interruption.json`. | Retain. |
| `w4-ann-1024-v2-corpus` | 3 / 2,450,000 | Manifest `6d655dbd…9c39` matches `corpus-identity.json`, `protocol-v2.json` and `verified-result.json`; attribution/requests retained. | Retain. |
| `w4-real-ann-corpus` | 3 / 181,719 | Initial 77-pair manifest `c10062ed…bfe2` matches `2026-12-10-real-ann-scale/corpus-identity.json` `initial_manifest_sha256`. | Retain. |
| `w4-real-ann-extended-corpus` | 3 / 469,972 | Final 192-pair manifest `1642e88a…9c39` matches scale corpus identity; extension provenance `794ca5ae…e648`. | Retain. |
| `w4-real-ann-extended-result` | 2 / 848,074 | Raw `result.json` SHA-256 `4a89fece…432f` matches README Result SHA; LF content equals committed `docs/research/2026-12-10-real-ann-scale/result.json` (working tree CRLF hash `832f9652…2e83`); unique `server.log` retained. | Retain. |

Duplicate-content check across the 11 directories found only required duplicates:
the predecessor two batches also copied into v2 as required by the resumable protocol,
the shared 192-pair manifest bytes in the two corpus directories, and upstream duplicate
docs inside the untouched `agentic-seo` clone.

### Cleaned scratch

`independent-seo-018/result-retry.json` (11,649 bytes, SHA-256 `d1f76873…4731`) was a
generated retry-envelope copy whose JSON deep-equals committed
`docs/research/2026-12-10-final-018/independent-retrieval.json["result"]`
(`independent-retrieval.json` SHA-256 `32081a3b…598d`). `reproduce.py.txt` reads only
`manifest.json`; attribution remains in `provenance.json`. The file was moved to
`D:\_archive\lv24-seo-optimizer\2026-12-19-backend-leftovers\independent-seo-018.result-retry.json`
and its hash verified after the move. All other files were preserved; no unique evidence
was removed.

## Verification

- `uv run ruff check .` — passed; `uv run ruff format --check .` — 495 files formatted.
- `uv run python -m mypy src` — success, 172 source files (`uv run mypy src` hits a
  local Windows uv trampoline canonicalization error before mypy starts; module invocation
  runs the same configured mypy).
- `uv run pytest -q` — passed (skips only the network-gated tests; 3 frozen ANN evidence
  tests passed explicitly).
- Scheduled task status `installed` + `matches=true`; generated XML/VBS present; no task
  execution; database hash/counts unchanged; Desktop and docs repositories untouched;
  `main` clean except this document; no worktrees or temporary branches.
