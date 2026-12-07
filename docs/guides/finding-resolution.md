# Evidence-bound finding resolution (schema 13, development)

The existing pairwise `report finding-lifecycle` remains read-only. This
additional command can explicitly mark one existing open issue fixed, and
optionally one matching open/in_progress task verified. It never creates a
task, changes a provider or acts as an automatic crawler/scheduler hook.

## Preparation and review

Use a workspace backed up and initialized by the candidate engine (schema
13). Migration 13 is additive: one receipt table and its index. Back up
before upgrading; never downgrade a migrated workspace in place. These
commands do not initialize, migrate or create a missing database.

Run two consecutive crawls for the same property using
`crawl --finding-observations` (or the same explicit page policy).
Record their run IDs. Both must have complete narrow evidence, the same
profile, origin, start URL, policy and crawl-settings fingerprints, and
nonoverlapping chronological windows. The current run must be the latest
persisted crawl of that property; an intervening or subsequent crawl
without evidence also blocks the transition. A run currently in progress
is not visible until persisted; quiesce crawlers/writers during review
and apply. This is not a site-wide completeness guarantee.

The selected existing issue must be open, exactly match the observed
URL/property/rule, and have last_seen at or after the previous run start
and strictly before current run start. Equal-second ambiguity blocks
apply. The rule must have explicit fail then explicit pass. Only
noindex-on-200 and canonical-mismatch are supported. Absence, suppression,
unknown, partial scope, accepted/ignored/fixed issues are not eligible.
A task is optional; select its ID explicitly. Its URL/property/rule must
match, its state open/in_progress and its update timestamp strictly before
the current run start. No bulk matching, no inferred task identity.

Preview (read-only, no provider calls):

```bash
lv24-seo tasks resolve-finding --issue-id 7 --task-id 3 --previous-run 12 --current-run 13 --json
```

Review the exact plan including both evidence hashes, snapshot hashes,
issue/task IDs and expected state changes. Confirm using the returned
plan_sha256, not a hash supplied by an untrusted source:

```bash
lv24-seo tasks resolve-finding --issue-id 7 --task-id 3 --previous-run 12 --current-run 13 --allow-write --plan-sha256 PLAN_SHA --json
```

The same command syntax works in PowerShell. Omit --task-id to leave every
task unchanged. The command re-reads both evidence records and selected
row fingerprints inside a BEGIN IMMEDIATE transaction, recomputes the plan
and rejects a mismatch. Apply atomically updates the selected records and
inserts a unique receipt; a failed write rolls back everything. No write
secret is needed for this local-only operation. No automatic provider
mutation or external write permission is granted.

The plan hash is the idempotency key. A repeat with identical selection
and hash returns the historical receipt (applied=false, replayed=true);
it never reapplies a transition, even after recurrence. A different plan
cannot reuse an issue/current-run pair. Ordinary existing issue/task
triage and recurrence behavior is unchanged; this is not an exhaustive
journal of all manual updates or automatic regression events.

```bash
lv24-seo tasks finding-history --issue-id 7 --limit 50 --strict --json
```

Read up to 100 receipts, newest current run first. Strict exit 5 indicates
omitted history; a missing/invalid database or malformed receipt fails.
Only compact evidence metadata and hashes are retained, never raw page
HTML or task payload/details. Input rows/receipts are limited to 64000
bytes. URLs can contain query parameters; review before sharing.
Fingerprints detect inconsistent bytes; they do not prove authenticity
against a malicious database writer. The receipt is historical local
evidence, not a claim that the issue is still fixed now.

The [platform qualification checklist](platform-qualification.md) records
concurrent apply, abrupt process-loss and schema 13 backup/restore tests.
These do not establish disk/power-loss durability.
