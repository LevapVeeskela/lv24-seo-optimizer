# W2 CPU-only software replay preparation (2026-12-15)

Branch: `fix/w2-cpu-only-flags-20261215` (separate worktree; **not merged**).
No browser, GPU, network or provider was used in preparing this worktree.

## Version / release distinction

This is a **proposed post-0.18.1 source change**, not part of the published
`0.18.1` wheel/sdist/npm or tag `v0.18.1` (`dfbe018`). The verified released
0.18.1 wheel (SHA-256 `3e6d50f28d81f2fbac1ded0d4cbc953dad6a5a236c75d17b5fca3ba6573e3065`)
does not contain these launch flags. Do not claim the released wheel has this
change; a future patch version and separate owner-approved browser qualification
would be required before any release claim.

## Change

`src/lv24_seo/crawl/render_worker.mjs` now passes an explicit immutable launch
argument list:

- `--disable-gpu`
- `--disable-gpu-compositing`

to Playwright `chromium.launch` in addition to `headless: true` and
`chromiumSandbox: true`. The existing supervisor sandbox is unchanged:
`systemd-run --user --scope` with memory/swap/tasks/CPU limits,
`bwrap --unshare-net --unshare-pid --unshare-ipc --unshare-uts`,
`--cap-drop ALL`, clear environment, fixed 25s deadline and exact-scope cleanup.
No sandbox flag is weakened.

## Device isolation qualification (offline, no browser)

`render_supervisor._argv` uses `bwrap --dev /dev`, which creates a minimal
device tmpfs inside the sandbox rather than bind-mounting host `/dev`.
The standalone `device-isolation.py.txt` uses the same device/namespace
prefix and a cleared environment. It runs only Python's JSON directory
inventory inside bwrap, with a 15-second timeout. It requires the exact
14-name minimal device set (including standard symlinks); unexpected,
missing or duplicate names, malformed output, stderr and command failure
all reject the preflight. This replaces the earlier DRM-only check.
Run inside WSL/Linux only as part of an authorized qualification:

`python3 docs/research/2026-12-15-w2-cpu-only/device-isolation.py.txt`.

The standalone inventory is not a check inside the actual replay process
and does not prove runtime GPU non-use. The tests mock subprocess and verify
the namespace prefix against the actual supervisor argv.

## Synthetic worker VM probe (no browser, not Chromium evidence)

`worker-mock-probe.cjs` loads the actual `render_worker.mjs` through Node VM
synthetic modules, never Playwright/browser. It checks the actual launch object
(including CPU-only args), package/version guards, launch failure, bad start
ack, crash refusal, context/page cleanup and result hash. Run from the repo
root:

```bash
node --experimental-vm-modules tests/node/worker-mock-probe.cjs
```

Expected: `WORKER_MOCK_PASS 6/6` and `source_sha256=...` for this source. This is
a synthetic module test, **not** Chromium/browser/GPU/network evidence; it does
not close the raw post-#161 browser replay artifact gap.

## Exact response header key regression (offline)

Run from the repository root:

```bash
node --experimental-vm-modules tests/node/worker-header-keys-probe.cjs
```

Expected: `44/44 PASS` (including fragmented I/O, exact resource size limit,
over-limit, empty and noncanonical Base64). Both probes are now mandatory in the
existing npm CI job; moving them under tests/ ensures changes trigger CI.
The original delimiter-joined key comparison accepted
three malformed header maps (5/8 PASS). Compare key counts and own-property
membership instead. The synthetic worker probe checks route rejection, no
result frame, and browser/context mock cleanup for invalid responses. This is
not real browser evidence or proof of an exploitable external input path.
The response must also match the broker's canonical MIME/UTF-8, cache, nosniff
and CSP values for the requested resource type. Eight malformed synthetic
responses previously passed; all are now rejected, with positive controls
for document, both JavaScript MIME types and stylesheet responses. This is
an independent worker-side check of the trusted broker contract, not evidence
of an externally reachable attack or runtime GPU non-use.

## Remaining gate (not claimed)

This branch does **not** execute Chromium and does not close the post-#161 raw
browser replay evidence gap. Before a browser replay can be claimed, an owner-
approved bounded run must:

1. run from this CPU-only worktree with an isolated synthetic fixture only;
2. verify the exact device inventory inside the actual scope before/after launch and
   verify launch logs contain both CPU-only flags;
3. verify zero residual `lv24-seo-replay-*.scope`, bounded elapsed time and
   zero public/network requests;
4. capture raw stdout/JSON and exit code, with no public-site/model/provider
   call, no GPU use and no sandbox weakening.

Until that run, the raw post-#161 WSL Chromium artifact remains missing and
must not be claimed.

## Canonical IPC response wire format (offline)

The supervisor start frame and ReplaySession responses use compact JSON with
ASCII-only keys and values. The worker requires exact JSON round-trip bytes
before checking the schema, rejecting duplicate keys (including nested headers
and body), alternate number spellings and extra whitespace. The synthetic
protocol probe covers six additional negative cases; this is not browser or
external exploit evidence.

Additional negative frame controls cover response ID/version and schema drift, explicit refusal, malformed UTF-8, empty/oversized frames, truncated JSON, incomplete IPC length/payload, and non-object JSON. All must abort the route, close the browser/context mocks, and emit no result.
