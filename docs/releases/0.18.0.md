# 0.18.0 — Evidence-first platform hardening (draft)

Status: proposed next minor candidate; not yet a public release or a 1.0 readiness claim; rollout requires exact release and deployment checks. The last published engine is 0.17.0 (2026-12-06), tag commit `303c0b20674c6af9aa6760acfaabfe02616c9437`. Do not modify that tag or publish different bytes at the same version.

## Highlights since 0.17.0

- Immutable collection discovery and coverage-aware content/traffic analysis, observed orphan topology, static image declarations, canonical and hreflang inventories, and offline regression output for CI.
- Explicit policy and finding evidence, local confirmed resolution receipts (schema 13), and bounded experiment/statistical diagnostics. Automatic alerts, model promotion, causal claims and provider writes remain disabled unless separately authorized by existing contracts.
- Bounded evidence graphs, local FTS5 index and retrieval diagnostics, deterministic action catalogue and optional explicit loopback review. No automatic execution or cloud fallback.
- Bounded sitemap inventory, aggregate HTTP request budget, cooperative cancellation, conservative address/robots policy, quota and response-time budgets, crawl throttling deferral and bounded decompression. Malformed and duplicate redirect locations are contained, non-followable 3xx statuses remain observations, and link graphs preserve nondefault ports.
- Stored report snapshots have bounded decoding and canonical JSON/content-hash verification; malformed snapshots fail rather than silently produce a comparison.
- Automated installed wheel/sdist/npm qualification, locked hash-checked runtime dependencies, CLI and MCP stdio checks; release publication is designed to consume the qualified artifacts and verify their recorded sizes, hashes, source SHA and version.

- Explicit isolated Chromium replay from immutable persisted evidence, bounded cancellation and Linux descriptor guards. No automatic rendering or arbitrary public browser navigation.
- Snapshot-bound typed model review, opt-in cloud consent and attempt accounting, strict priority coverage and hash-bound ANN sketches; no model promotion or automatic execution.
- Persisted managed crawl jobs, atomic run links, progress checkpoints, lifetime guards and explicit interrupted-job reconciliation; no automatic replay after process loss.
- Frozen protocol v2 shared-shock sensitivity; independent diagnostics show that conditional bounds cannot repair invalid independent-pair inference.

## Compatibility

The candidate uses schema 17 (finding resolution receipts and managed-job identity, run links, progress and lifetime guards). A fresh synthetic schema-12 to schema-17 upgrade rehearsal on functional main f5281e5 preserved all 25 original table fingerprints (eight populated), the migration-ledger prefix, snapshots and delivery history. The new backup/restore and separate old-schema rollback both passed. Stop old writers and verify a workspace-specific backup before migration; never downgrade a migrated database in place. See [schema 17 evidence](../research/2026-12-14-schema17-upgrade/README.md).

The writable engine now refuses unsupported migration ledgers before WAL setup or schema mutation; this is not a cross-version writer lock. Existing twelve MCP tools plus the additive evidence tool remain the stable 13-tool inventory. No new required external service or mandatory LLM. Network and decoder budgets are cooperative/operation-specific, not hard operating-system deadlines or whole-process memory guarantees. Statistical/model quality remains unqualified for automatic decisions. Desktop 0.9.9 bundles 0.15.3; its coordinated update is a separate gate.

## Release freeze checklist

- [x] Integrate reviewed PRs through #158; functional main f5281e5 passed CI run 49325868454. Recheck exact tagged release through its own build/verify gates.
- [ ] Confirm proposed minor version with the owner. Align pyproject, package version, npm, MCP registry metadata and lock; run `uv lock --check` and `uv sync --locked --extra dev`. No dependency refresh in a version-only update.
- [ ] Pass full offline suite, lint, formatting, types, schema drift and the complete Linux/Windows/macOS CI matrix on the exact candidate.
- [ ] Qualify the actual wheel and sdist and packed npm launcher using `scripts/qualify_distributions.py`; retain source SHA, lock and artifact digests. Repeat against downloaded build artifacts in build-only release workflow. Publication/provenance paths need actual release authorization to verify.
- [ ] Identify authorized local and server installations, maintenance window, verified backups and rollback artifacts. Rehearse restore with real workspace copies before any rollout; do not migrate live data during preparation.
- [ ] Qualify Desktop pins/installers/updater separately; live provider and selected-model calibration remain separate gates. Do not label synthetic tests as production readiness.
- [ ] After owner approval only, create a new immutable tag and verify PyPI, npm and MCP Registry, then follow the documented staged rollout and post-release verification. Never run real provider writes as smoke tests.

No publication or deployed runtime change is claimed here. Registry and platform verification must be recorded after release.

## Final candidate evidence (2026-12-10)

See [coordinated release preflight](../research/2026-12-10-final-018/README.md) for merged crawler fixes, exact distribution qualification, controlled public HTTPS, independent accepted-answer retrieval, pending signed installer/macOS runtime gates and the ordered owner-approved rollout plan. No production pin or release authorization has changed.
