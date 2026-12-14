# W2: isolated Chromium replay worker (experimental)

## Implementation

- Fixed Node/Playwright worker shipped with the Python package.
- Versioned bidirectional length-prefixed IPC with a readiness acknowledgement
  only after the parent verifies cgroup v2 resource controls. The parent owns
  all approved resources; the browser never uses route.continue/fallback/fetch.
- Explicit Linux-only supervisor: bubblewrap network, PID, IPC and UTS
  namespaces; dropped capabilities; clear environment; read-only system runtime,
  Playwright package and browser mounts; private temporary filesystem. No
  fallback on unsupported platforms. Chromium sandbox requested, no
  --no-sandbox flag.
- Transient user systemd scope: 1 GiB memory, swap disabled, 128 tasks,
  CPU quota 100% (one core equivalent), fixed 25-second wall-clock deadline.
  Nonblocking bounded reads and writes, worker exit, output EOF, and empty
  cgroup are checked. On errors, stop the exact scope, terminate launcher,
  wait and verify that the scope is empty; reject capture if unverified.
- Replay DOM capped at 500000 UTF-8 bytes and SHA-256 verified. Observed
  broker refusal, popup/frame/download/crash or route error rejects capture.
  Capture.complete is always false: no result attests full page rendering.
- acquire_and_render_replay is an explicit trusted-caller API using the
  existing public-only Fetcher acquisition path; unsupported runtime and
  cancelled acquisition are rejected before launch. The production crawler,
  CLI and Desktop are not wired to invoke it automatically. Cancellation
  during the worker uses the fixed deadline, not the crawl stop token yet.

## Qualification on WSL Ubuntu

Pinned Playwright 1.65.1 and Chromium Headless Shell 159.0.8154.6 were
installed in a dedicated persistent directory under the WSL home, not on
Windows or in the system runtime. The recorded isolation probe and API smoke
used only synthetic HTML/JS and a local HTTP/file canary. No public-site crawl
or credentials. The separate probe observed distinct network/PID namespaces,
no loopback hits, absent host file/Windows mount/environment canary, and
Chromium renderer Seccomp=2 without --no-sandbox. This is not a proof of
all possible egress or all browser security behavior.

The API smoke ran three positive captures (identical DOM SHA-256), blocked an
unapproved same-origin script, rejected infinite JS, and enforced a shortened
three-second external deadline. Residual replay scopes were zero. The
readiness gate verified the actual memory/swap/task/CPU cgroup controls for
each accepted worker. An early race between launcher exit and pipe EOF was
fixed by polling until EOF and cgroup empty within the deadline. CSP can block
a request before the broker sees it; absence of broker refusal never proves
completeness. Results and trusted synthetic reproduction scripts are retained
in this directory.

## Reproduction (Linux/WSL, not production)

Use a dedicated trusted runtime directory
~/.local/share/lv24-seo-w2-qualification, copy package.json and
package-lock.json from the sibling 2026-12-10-render-parity research directory.
Install with npm ci --ignore-scripts --no-audit --no-fund, then run the
pinned Playwright CLI install chromium --only-shell with
PLAYWRIGHT_BROWSERS_PATH pointing at the runtime's browsers directory.
For the separate isolation probe copy probe.mjs.txt to
w2-browser-probe.mjs inside that runtime and probe.py.txt to a temporary
Python script. Run with PYTHONPATH set to the repo src directory.
For the supervisor smoke run supervisor-smoke.py.txt as a Python script
with the same PYTHONPATH. Both scripts intentionally use only their own
synthetic fixtures; never change them to navigate arbitrary sites.

## Remaining gates

The runtime is trusted and not an attested or signed browser distribution;
system /usr and font configuration are read-only but not a minimal
hermetic filesystem. Qualification is WSL-only, not native Linux distros,
Windows or macOS. Broader canary matrix, public network/provenance
qualification, integrated cancellation, independent sandbox/security review,
production CLI/crawler opt-in and distribution qualification remain open.
Do not enable arbitrary public-site JavaScript rendering by default or use
a partial DOM to resolve a finding.

### Cooperative cancellation after launch

The same caller-owned CrawlCancellation token now reaches the renderer. With a token, nonblocking IPC readiness and worker exit are polled in 50 ms slices; cancellation is checked before acknowledgement, before returning a capture and again after scope cleanup. It never bypasses the existing exact-scope stop and verified-empty requirement. The bounded systemd scope lookup and cleanup can take longer than a poll slice; this is not an immediate-kill SLA. No default crawler activation or platform fallback.

Synthetic real WSL Chromium test: cancellation triggered after the approved script request during an infinite script, returned isolated replay cancelled in 1.568 s total, zero residual replay scopes; subsequent fresh replay succeeded (130 bytes, complete=false). No public network. Reproducer: cancellation-smoke.py.txt; captured stdout: cancellation-result.jsonl. Native Linux outside WSL, Windows and macOS remain unqualified.

### Explicit CLI integration

The optional report render-replay command requires an explicit --allow-network
flag and trusted runtime path. It compares root bytes from the same acquisition
with the captured DOM, reports only markup summaries and exact hashes, records
actual parent HTTP attempt count and always marks coverage partial.
Strict successful capture returns exit 5; no storage or finding changes.
The synthetic actual CLI-to-Fetcher-to-Chromium test used MockTransport only:
three GET attempts, no cookie forwarding, H1/title/word_count changed,
158-byte DOM, zero residual scopes, no public network. SIGINT handler restored.
See cli-smoke.py.txt and cli-result.json.

### W10: opt-in ordinary crawl snapshot replay

The additive crawl interface requires explicit trusted Linux runtime and
separate consent for post-crawl resource acquisition:

    lv24-seo crawl --start https://example.com/ --max-urls 20 --render-runtime /trusted/runtime --render-script https://example.com/app.js --render-allow-network --strict --json

Only a stored, serial, robots-respecting crawl is eligible. Runtime and
explicit same-origin allowlist are checked before crawl acquisition. The
start page's exact successful same-identity HTML bytes are retained only
within this invocation (500 kB ceiling). Raw observations are committed
first. Their exact evidence digest and root snapshot digest are checked
before new resource acquisition and rechecked before and after replay.
The trusted parent reacquires robots and only explicitly listed scripts
or stylesheets, without reacquiring the root. The browser remains in the
existing verified isolated scope, with no network fetch-on-miss. The new
report is a separate partial diagnostic under data.render_replay, with
separate request count/budget; raw crawl counts and findings are unchanged.
Failures leave the raw committed crawl intact and return a nested error.
No automatic resource discovery, capture on managed jobs, browser fallback,
subresource contemporaneity claim, or rendered finding mutation.

Actual WSL Ubuntu Chromium 159.0.8154.6 synthetic smoke ran the ordinary
crawler with real Fetcher and MockTransport, then actual isolated Chromium.
Three crawl requests, two post-crawl requests (robots and script), only one
root request, changed H1/title, exact persisted root binding, one raw run,
no replay writes on the Store and zero residual scopes. See
crawl-snapshot-smoke.py.txt and crawl-snapshot-result.json.
41 targeted regression tests passed on Windows; browser qualification
is WSL only. Public-site, native distribution and independent security
qualification remain open.


### Readiness and termination guard regression (2026-12-14)

The parent rejects malformed namespace identifiers before scope verification
or the start acknowledgement. Offline regression tests also reject a result
without an approved root document, trailing IPC data and a nonzero worker
exit. Namespace syntax and worker-reported identity are not independent
kernel attestation or a substitute for native sandbox qualification.
