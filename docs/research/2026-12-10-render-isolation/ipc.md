# W2: offline replay IPC and acquisition boundary

The trusted parent owns approved bytes; a worker may request only a bounded
route decision. Version 1 uses a four-byte unsigned big-endian length and
UTF-8 JSON. Requests are capped at 8192 bytes and use strict schemas and
monotonically increasing IDs (1–64). Response bodies are base64 and bounded
by the broker resource and session limits. Malformed frames, duplicate keys,
invalid types, replayed IDs and I/O failures poison the channel. A refusal
or absence of an approved document marks the session incomplete.

The separate acquire_replay function accepts an explicit root-first
same-origin document/script/stylesheet allowlist from the trusted caller.
It validates the entire list before I/O, creates a fresh public-only Fetcher,
pins DNS using the default transport, and rejects redirects, blocked robots
rules, unavailable/malformed robots responses and bad resource outcomes.
Only 404/410 are treated as absent robots.txt. Pacing and cancellation remain
with Fetcher. At most 33 HTTP attempts (including robots and any retry), 500 KB
per response and 2 MB of replay bytes are permitted. Robots bytes are outside
the replay bundle. Stateless Fetcher mode sends no cookie values; normal
crawler behavior is unchanged. SHA-256 binds acquired bytes for replay, not
an independent attestation of site content.

Tests use a real Fetcher with a synthetic transport; they do not prove
production egress isolation or Chromium behavior. This is a parent-side
protocol and acquisition implementation, not a process launcher or security
sandbox. No live browser navigation or CLI/crawler integration is enabled.
A supervisor must enforce wall-clock deadlines, process-tree termination,
CPU/RAM limits and OS-level network/filesystem isolation before any untrusted
worker runs. Absence of refusals does not establish a complete DOM.
