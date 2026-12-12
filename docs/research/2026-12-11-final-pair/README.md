# Coordinated candidate qualification — 2026-12-11

Status: HOLD publication; qualification only. Latest reviewed functional trees
at Backend main 9d600402b46e93653c077bf299e07b99cc35b0a8 and Desktop main
2e1852bedf837377b0ff33661b1b05d4a054bfb3. Both local main checkouts were
fast-forwarded and clean. Git diff --exit-code confirmed exact tree content
equivalence to their respective reviewed PR heads below. This does not claim
a bit-identical future tag build.

- Backend PR #135, head dae046960d1e3582f613a9f3b901c6cf64c5b330: all ten CI
  gates passed. Release dry run 48761023492 succeeded: build and verification
  jobs passed; all three publication jobs skipped. Downloaded wheel, sdist
  and npm tarball independently matched the size and SHA-256 in the retained
  backend-qualification.json. Wheel and sdist each passed 15 CLI contract
  tests, MCP inventory and npm launcher checks passed.
- Desktop PR #61, head 993a9c11dcfaf82535975b2266af8550b66cfc4a: all seven CI
  gates plus Snyk passed. Windows installer run 48761017692 succeeded.
  Retained desktop-installer-017.json confirms baseline 0.9.9 to candidate
  0.10.0, pinned engine 0.17.0, install, upgrade, manual rollback, signed
  check/download/install, and uninstall preserving synthetic data. Test-only
  signing key; no production trust root or OS signing.
- The next exact-wheel qualification uses the already verified 0.18.0
  wheel from run 48761023492 (source head dae0469, equal to merged functional
  tree) with Desktop source 2e1852b. The workflow pins all three identifiers
  and verifies the release-run source and wheel SHA before building.
  macOS arm64 and x64 DMG native launch, and Windows exact-wheel installer
  lifecycle are separate gates; not yet certified in this record.

The existing published Desktop engine pin remains 0.17.0; no unpublished
qualification wheel is substituted into the production pin. Hosted runtime
qualification is not physical Mac validation or notarization. Linux packaged
runtime must be requalified against the final combined version. No tag,
package publication, production rollout, paid signing or real cloud call.
Research-only docs may continue to change; any change to functional source
or release configuration requires a fresh applicable qualification.
