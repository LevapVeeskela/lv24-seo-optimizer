# WSL offline process isolation and replay policy

Trusted Python 3.12.3 process, bubblewrap 0.9.0. Separate network and PID
namespaces, cleared environment, read-only runtime mounts and a temporary
writable directory. Baseline host loopback canary reachable from host;
zero connections from sandbox. Host home, synthetic secret file and
Windows mount absent; effective capabilities zero. Actual Linux Chromium
was not available in the tested environment. This is not a browser or
production sandbox qualification; CPU/RAM limits and browser process-tree
termination have not been qualified.

The independent ReplayBroker only accepts explicit exact-URL, hash-bound,
successful, nonredirected same-origin UTF-8 document/script/stylesheet
bytes from a caller. It never fetches a resource, never forwards cookies,
and refuses unapproved methods, frames, navigations, MIME or resources.
Limits: 32 resources, 500000 bytes per resource, 2 MB input bundle,
64 route attempts, 4 MB served bytes, shared under a lock. Any refusal
marks incomplete, but absence of refusals does not prove complete render.
Sanitized CSP and headers make this a restricted replay, not an exact
reproduction of site policy. Resource provenance, DNS/robots/pacing,
browser process isolation, IPC and live rendering remain separate gates.
No public network, browser launch or production crawler integration.
