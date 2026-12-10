# Raw vs hydrated markup: trusted Chromium fixture

Playwright 1.65.1 installed from the existing npm cache in a disposable
research directory, Chromium 159.0.8154.6, Chromium sandbox requested.
Three synthetic document/script replays with no public-site navigation.
All three changed title, canonical, robots, H1, links and word count.
One added link, no removed links; noindex changed from false to true.
The local HTTP canary received zero requests, WebSocket intercepted once
per run, no Service Worker registrations. Routing is not an OS security
boundary and these observations do not prove all egress is blocked.

The Backend report render-parity command consumed the actual serialized
DOM snapshots; all three results identical, exit 0, input bytes unchanged.
The report deliberately does not attest that capture occurred in a browser.
Use the retained package.json and package-lock.json in a disposable
directory, rename smoke.mjs.txt to smoke.mjs, npm ci --ignore-scripts,
and use the matching installed Chromium. The script runs only its own
trusted fixture; do not change it to visit arbitrary URLs.

## Production renderer gate (not implemented)

Current Fetcher pins public DNS answers and validates every redirect hop.
A direct Playwright navigation would bypass that contract. The browser
must instead run under a verified OS-level network-denied and filesystem
restricted sandbox with no inherited secrets, persistent profile, proxy
or browser remote debugging interface. Route fulfillment should use only
bounded, already-approved bytes from a separate Fetcher broker (GET only,
same-origin, public IP pinning, robots and pacing, redirect and body caps).
Block Service Workers, WebSockets, downloads and unknown destinations.
Never call route.continue/fallback/fetch to reach arbitrary URLs.
Worker/process CPU, RAM, wall time and rendered-byte budgets must be
enforced externally, including process-tree termination. Verify canaries
for DNS rebinding, private/IPv6/link-local, redirects, WebRTC, service
workers, WebSockets, file URLs, downloads, popups and exhaustion.
Fail closed if isolation or browser runtime is unavailable; no partial
render may resolve a finding. Do not enable live rendering on Windows,
Linux or macOS until that platform's isolation and broker are qualified.

References:
- https://playwright.dev/python/docs/network
- https://playwright.dev/python/docs/api/class-browsercontext
- https://playwright.dev/python/docs/docker

An offline exact-resource replay policy and a trusted WSL process isolation
probe are documented in [render isolation](../2026-12-10-render-isolation/README.md).
Neither qualifies a production browser.
