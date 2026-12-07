# Windows distribution and schema upgrade evidence (2026-12-07)

## Distribution gate, first execution

Source `a2ec9bf4520e222e6198f7055a9ff2496099b93b` includes the shared bounded
HTTP decoder but precedes the snapshot-integrity change. The new
`scripts/qualify_distributions.py --offline` gate completed successfully on
Windows 11 / Python 3.12.10. Installed wheel and sdist each passed all 15
frozen CLI contracts and MCP stdio initialization/tool listing (13 names,
protocol 2025-11-25). The npm tarball was packed/installed locally and
the real launcher returned the expected engine version and exit code 2.
Artifact hashes are in [qualification-pr70.json](qualification-pr70.json).
This is intermediate evidence, not a released package or a qualification
of later commits.

## Synthetic schema 12 -> 13 upgrade and rollback

Rebuilt wheels offline from the published v0.17.0 tag's source
(`303c0b20674c6af9aa6760acfaabfe02616c9437`) and snapshot-integrity
candidate `eb0e661631475ac2b060a771d57142daa5122a1f`. Each uses its
own committed runtime lock, with hashes verified. Rebuilds are not
claimed to be byte-identical to public release artifacts.

Seeded a disposable schema-12 workspace with eight populated tables,
then created a backup using the old CLI and restored into a separate
directory using the new CLI. Opening with the new Store applied schema 13.
All 25 old application tables (excluding the migration ledger and SQLite
internal tables) retained the same canonical row fingerprints, including
BLOB bytes. The old 12 ledger rows were identical; migration 13 was
appended. A repeat migration returned no work. Both stored snapshots
and both delivery-history entries were readable. A new backup restored
to another directory preserved all application table fingerprints; a
separate read-only comparison confirmed its complete migration ledger
matches. Restoring the original archive with the old CLI preserved
schema 12 and every old row fingerprint. The source database and old
archive hashes did not change. quick_check and foreign_key_check passed.

The original diagnostic is [upgrade-rehearsal.py.txt](upgrade-rehearsal.py.txt),
and [upgrade-rehearsal.json](upgrade-rehearsal.json) records the exact
source/lock/artifact/archive and row hashes. To repeat on Windows, use
a fresh scratch parent containing detached, clean source worktrees
named wt-upgrade-v017-20261207 and wt-snapshot-integrity-20261207 at
the exact commits above. Run the script from a third clean checkout
under that parent, using Python 3.12 and uv with cached build and runtime
dependencies. It refuses to overwrite an existing rehearsal directory.

This checks a synthetic, sparse fixture, not every possible real database
or every schema definition. No provider calls, actual customer data,
production restore, desktop installer or release publication. The rollback
restores old data into a separate directory; it does not downgrade a
migrated database.

## SHA-256 of retained files

- qualification-pr70.json: `64036f4b2a045b1dd9df3a96f116883bd020ca7b66722ab767099e409d0724a4`
- upgrade-rehearsal.py.txt: `b0aa8868a0cf7af2b82e7b71e6c48a7d26ef021833ac1619ed8ee86932db165d`
- upgrade-rehearsal.json: `f5c3e9870a35e878af8a9b211b7f12a445bc5f2964c9630fc3fe8b7488b24487`
