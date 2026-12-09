# Coordinated release 0.18.0 / Desktop 0.10.0 — preflight

**Status: HOLD for runtime gates and explicit publication approval.** This is
a release preparation record, not a tag, a publication or a live rollout.

## Qualified snapshot (2026-12-10)

- Backend PR 84 merged at 0946ad899ef0151ce54d78ac89c2a96793d9f9bc.
  Candidate 121b18f passed all ten CI jobs; exact merged snapshot passed
  build-only release run 48421778578. Downloaded wheel, sdist and npm
  tarball independently matched the recorded size and SHA-256.
- Desktop PR 39 merged at 492c15555dfc7b84dd5203fbd28451c97852220d
  after nine checks, including Windows install, upgrade, manual rollback,
  reupgrade and uninstall with synthetic data preservation (engine 0.17.0).
- Desktop PR 41 (f786fdd49cef8902506f9ab1f5efa19d26cc589f) adds
  an actual signed NSIS download/install harness with throwaway key.
  Release-mode compile passed locally; full CI not yet certified.
- Backend PR 86 (c839743) adds exact-wheel Windows and macOS x64/arm64
  candidate qualification. Run 48422866194 pending. The wheel is obtained
  directly from the successful Backend release dry run. No publication.
- Windows NSIS/portable and Linux DEB/GUI earlier qualification remains
  evidence for its historical candidate, not identical final binaries.
- Public HTTPS smoke: three origins, six requests, three HTTP 200,
  verified TLS and robots gates; no public-site load test or provider writes.
- Independent known-answer retrieval: 32 accepted Webmasters Stack
  Exchange Q/A pairs, fixed prior to scoring. FTS5 vs Qwen3 Q8 nDCG@5
  .85249 vs .94761, Recall@5 .90625 vs 1.0, MRR@5 .83438 vs .92969.
  No model promotion. One positive label per question; other answers
  unjudged, no independent adjudication of factual SEO advice.

The local frozen corpus was fetched using Stack Exchange API v2.3 and
contains CC BY-SA 4.0 content. The public evidence retains source links,
author attribution, query/document IDs, rankings and manifest hash; exact
transformed source text is retained locally with attribution, not uploaded.
See https://webmasters.stackexchange.com/help/licensing and the attribution
records in independent-retrieval.json. No external API keys.

## Release gate order

1. Merge PR 41 and PR 86 only after all checks succeed. A cancelled/unavailable
   hosted runner is not a pass. Confirm the real signed lifecycle and both
   macOS DMG runtime checks, retain artifacts. Failure to see a native window,
   notarization limits, rollback/restart and signing boundaries are explicit.
2. Freeze new final Backend main SHA after all changes and docs. Run full
   platform CI and dispatch release.yml on that branch with
   publish_registry=false. Confirm metadata, lockfile, notes, all three
   artifacts and their qualification report. Recheck that 0.18.0 is not
   already published; do not overwrite or reuse an existing release version.
3. Before any deployment, verify owner authorization, free-runner budget,
   backup/restore rehearsals, old installer availability and schema-13
   compatibility. Rollback uses a separately restored compatible workspace,
   not a migrated DB opened by an older engine. No real provider writes.
4. **Owner publication gate:** after approval, tag the exact frozen Backend
   commit v0.18.0. The tag release workflow builds and qualifies its own
   artifacts again and publishes those verified bytes (the dry-run archives
   are not a claim of bit-identical rebuild). Verify PyPI version and SHA,
   npm package version and integrity, then MCP Registry metadata. Stop on
   partial failure; resume only the missing publication safely, never
   republish existing version bytes. Do not start Desktop publication yet.
5. On a new Desktop pin branch after public engine availability, update
   minimum/pin and cli-checksums.json to 0.18.0, regenerate contracts using
   the actual published engine, inspect generated diffs, and rebuild each
   platform with reviewed dependency locks. Record platform sidecar
   checksums from actual builds; no qualification-only wheel can enter a
   release pin or publish stage. Keep Desktop version 0.10.0 aligned across
   package.json, package-lock, Cargo.toml, Cargo.lock, and tauri.conf.json.
6. Merge the reviewed pin PR only after all Desktop CI jobs pass. Run
   Desktop build with publish=false, engine_version=0.18.0 and signed=false
   (no paid OS signing). Verify artifact inventory, hashes, bundle resources,
   updater signing and signed version, NSIS/portable, Linux AppImage/deb/rpm,
   macOS DMG/app on both architectures. Test actual app upgrade/restart,
   including failure and manual recovery; confirm the local test-only
   signing key is not the production trust root.
7. **Owner Desktop publication gate:** use the manual Desktop workflow
   at the exact approved pin commit, publish=true, tag=v0.10.0, signed=false.
   The owner-approved release environment must contain the existing updater
   signing key. Never log/export it or substitute the test key. Verify
   SHA256SUMS, latest.json platform inventory and signatures, public assets,
   and download the installer for a separate final smoke.
8. Roll out first to authorized test installations with verified backups.
   No automatic downgrade; manual reinstall plus compatible workspace
   restore if required. Record outcome and stop on unexpected regressions.

No production pin, tag, publication or deployment was performed during
this preparation. Independent relevance evidence is a diagnostic only.

## Final Windows follow-up

The exact wheel from successful release dry run 48421778578 was independently
rebuilt as a qualification-only Windows sidecar with PyInstaller 6.22.3;
see final-sidecar-build.json. The packaged executable passed its version
probe, a bounded one-page public example.com crawl (3/7 allowed requests),
and actual backup/restore with 27 table fingerprints unchanged. The first
diagnostic omitted the data directory and ran without a store; a fresh
workspace with the directory created passed all persistence checks.
A separate replay restored the synthetic 100k-page / 400k-issue database
using the same executable: all 27 fingerprints matched, source and archive
unchanged, quick_check ok and foreign_key_check empty. No live workspace
was accessed. See final-packaged-public-recovery.json and
final-packaged-100k-recovery.json.

In a detached Desktop 492c155 checkout, an isolated hash-locked Python
environment installed that exact wheel. Contract generation and its
subsequent check passed; all 25 modified files differ only by substitution
of 0.17.0 with 0.18.0 (line endings normalized). Production engine pin
remains 0.17.0. See final-contract-compatibility.json.

Desktop PR 41 signed installer lifecycle run 48422451613 succeeded.
The downloaded installer-lifecycle report records all five steps including
signed check/download/install and uninstall preserving synthetic data.
It used the published engine 0.17.0 and ephemeral test signing key, not
production signing credentials. See signed-lifecycle-017.json. Actual
0.18.0 signed lifecycle and both macOS runtime checks in PR 86 remain
separate gates; this evidence does not certify their outcome.

## Exact-wheel Windows and macOS ARM64 runtime evidence

Run 48422866194 completed the exact-wheel Windows job (148728559050)
and macOS ARM64 job (148728559604) successfully. Downloaded evidence
confirms the 0.18.0 wheel digest, all five Windows installer lifecycle
steps including signed download/install, and the macOS ARM64 DMG,
extracted engine version, ad-hoc code signature and native window.
See exact-wheel-runtime-windows-arm64.json. Intel macOS remained
in progress when these records were retained. No production trust root,
notarization, automatic restart test or deployment.

## Platform gate completion and subsequent development

Intel macOS job 148728559576 in run 48422866194 also passed; downloaded
evidence in exact-wheel-runtime-macos-intel.json. All 13 PR 86 checks and
all 9 PR 41 checks succeeded; merged Backend da4b482 and Desktop e85e0be.
These complete the specified historical exact-wheel platform checks, not
Apple notarization, Linux AppImage end-to-end update, or GUI restart.

Development continued after this snapshot (hybrid RRF PR 90, frontier guard
PR 91). New code is outside the qualified wheel 0946ad8. Do not release
an unqualified new main or attribute old artifacts to it; freeze, rerun
release qualification, and coordinate the Desktop pin against the actual
published engine when authorized.
