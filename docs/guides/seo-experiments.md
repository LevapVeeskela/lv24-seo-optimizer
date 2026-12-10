# Fixed paired SEO experiments (experimental)

Before any intervention, define and archive the exact protocol bytes and
SHA-256 in an independently dated record. The command verifies bytes, not
that they actually existed before the intervention. The default evaluation does not create a ledger, choose cohorts, modify a site or verify the change.

Example protocol (abbreviated: at least 20 eligible pairs needed for a
conclusive descriptive report):

```json
{
  "version": 1,
  "hypothesis": "Improving treatment snippets increases clicks",
  "dataset_id": "REPLACE_WITH_64_HEX_DATASET_SHA",
  "pre1_start": "2026-10-01",
  "window_days": 7,
  "metric": "clicks_per_page_day",
  "direction": "increase",
  "mde": 2,
  "max_pretrend": 0.5,
  "pairs": [
    {"treatment": "https://example.com/t1", "control": "https://example.com/c1"}
  ],
  "stopping_rule": "fixed_three_windows_no_early_stop"
}
```

All fields are required; 1..200 disjoint exact canonical URL identities,
one origin; no wildcard or automatic matching. Dates define three adjacent
equal windows of 7, 14, 21 or 28 days; intervention starts at the third
window. MDE is an explicit practical gain threshold (clicks per page per
day), NOT a calculated statistical minimum detectable effect. The
positive pretrend tolerance must not exceed MDE. Select matching pages
using pre-intervention criteria and record the rationale externally.
Do not select pairs or change thresholds after seeing results.

Use stored final GSC page-only byPage collections with identical dataset
ID and cap. Discover candidates via `report collections --profile page`.
Keep exact protocol SHA-256 from the archived bytes, then evaluate:

```bash
lv24-seo report seo-experiment --protocol protocol.json --protocol-sha256 PROTOCOL_SHA --pre1 SHA1 --pre2 SHA2 --post SHA3 --strict --json
```

Four confounder flags default to unknown: `--concurrent-release`,
`--algorithm-change`, `--tracking-change`, `--cohort-interference`.
Allowed values: clear, present, unknown. Clear means an operator explicitly
attests their assessment; the command does not verify it. Any present or
unknown value blocks a conclusive verdict. Independently document the
technical intervention and verify it before attributing traffic changes.

For each declared pair, compute per-page daily mean clicks in each window.
The placebo pretrend is (T2 - T1) - (C2 - C1); post difference-in-differences
is (T3 - T2) - (C3 - C2). Each pair has equal weight. No missing row is
imputed to zero. Explicit observed zeros are valid after intervention.
Both baseline windows must have at least 10 clicks and 100 impressions
for each page. All declared pairs must be observed and eligible and at
least 20 pairs are required. Capped collections block conclusions.

Use a deterministic nominal 95% percentile bootstrap over matched pairs
(2000 resamples, seed 20261209). The pretrend interval must fit entirely
within the declared equivalence tolerance. The post interval width cannot
exceed twice the practical MDE. A lower endpoint >= MDE yields
observed_gain_above_mde; upper endpoint < MDE yields observed_gain_below_mde.
Otherwise inconclusive. The latter is not proof of no effect. Intervals
crossing the threshold, missing pairs, insufficient volume, pretrend and
confounder failures all return strict exit 5. Exit 0 means the narrow
descriptive screen completed, not a causal success or actual statistical
power guarantee. Bootstrap assumptions (independent exchangeable pairs)
may fail for pages on one site; aggregate windows cannot test all trends.
No correction for repeated attempts; do not cherry-pick or rerun to stop
early. No automatic action is authorized, technical_fix_verified is false.
No network or database writes/migration; URLs may contain sensitive query
parameters, review output before sharing. Real calibration, trusted
preregistration attestation, interrupted time series, and power analysis
remain future work.

The [synthetic dependence diagnostic](../research/2026-12-07-pair-bootstrap-diagnostic/README.md)
found nominal coverage near 94–95% for independent Gaussian pairs but only
40–42% with shared shocks. This is not a calibrated confidence interval for
a site-level causal effect. Even a favorable descriptive verdict cannot
authorize deployment or a claim of statistically established uplift.

## Local immutable experiment archive

Choose an existing private archive directory. Preview exact protocol bytes,
then confirm the write with the independently recorded SHA-256:

```bash
lv24-seo report experiment-register --protocol protocol.json --protocol-sha256 PROTOCOL_SHA --archive-dir experiments --json
lv24-seo report experiment-register --protocol protocol.json --protocol-sha256 PROTOCOL_SHA --archive-dir experiments --allow-write --json
```

The artifact is named `protocol-PROTOCOL_SHA.json`. Its bytes are identical
to the original protocol. Use the same hash and archived file for evaluation,
and opt in to retaining the full result:

```bash
lv24-seo report seo-experiment --protocol experiments/protocol-PROTOCOL_SHA.json --protocol-sha256 PROTOCOL_SHA --pre1 SHA1 --pre2 SHA2 --post SHA3 --archive-dir experiments --allow-write --strict --json
```

Confounder flags still default to unknown. The archive requires that the
protocol was already registered; no automatic registration after evaluation.
The full result envelope (including collection IDs, dataset, method, version,
confounder attestations, pair results and limitations) is serialized to
canonical JSON before adding the output receipt. The receipt gives the
exact SHA-256 and filename `result-PROTOCOL_SHA-RESULT_SHA.json`.
Valid inconclusive results are archived too, including strict exit 5.
Failed evaluations are not archived. Identical retries are idempotent.
A different result is stored separately rather than overwriting evidence.
Do not use the archive to cherry-pick or repeatedly stop experiments.

Artifacts are staged in a private temporary directory and atomically
hard-linked without overwriting. Conflicts and altered artifacts fail
closed, including symlinks. Requires a trusted local filesystem supporting
hard links; Unix mode 0600, Windows relies on the directory ACL.
No workspace DB migration, trusted timestamp, tamper-proof external ledger,
cross-experiment power calculation, lifecycle UI or automatic deployment.
Keep the hashes independently, archive before intervening, and protect the
sensitive hypotheses and URL identities. Local storage alone cannot prove
that a protocol existed before an intervention.


### Hash-bound result preview and archive

For clients that confirm a specific evaluation (including Desktop), first run
the same evaluation with `--preview-result` instead of the archive/write
options. The returned `data.archive_preview.result_sha256` binds the exact
canonical evaluation envelope before the preview receipt is attached.
Then repeat the same command, with the same strict mode, configuration,
protocol, collection IDs and confounder attestations, replacing
`--preview-result` with `--archive-dir DIR --allow-write --expected-result-sha256 RESULT_SHA`.
A mismatch rejects the archive write before creating the result; a matching
inconclusive evaluation remains eligible for archival. The digest covers the
serialized evaluation, not an external attestation of the underlying data.
Preview never writes, and expected digest is accepted only on an archive write.
Older explicit CLI writes without a digest remain compatible; GUI clients must
gate on `report.experiment_result_binding.v1` and always supply the digest.


## Planning-only power approximation

Before intervention, choose an assumed true effect, pair SD and variance
inflation factor from independent historical evidence or explicitly
labelled scenarios. Units are clicks per page per day. Example:

```bash
lv24-seo report experiment-power --protocol protocol.json --protocol-sha256 PROTOCOL_SHA --assumed-effect 5 --pair-sd 5 --target-power 0.8 --design-effect 1 --strict --json
```

For n pairs, SE = SD * sqrt(design_effect/n). Nominal probability that
the lower endpoint of a known-variance two-sided 95% normal interval
exceeds the practical MDE is Phi((effect-MDE)/SE - 1.959964).
The sample requirement is the maximum of the existing minimum 20,
the power requirement and the half-width <= MDE requirement.
If the assumed effect is at or below MDE, the target cannot be reached.
The current fixed protocol supports at most 200 pairs; larger plans
are explicitly infeasible under that contract. Extremely large requirements
are reported as null above the one-billion reporting bound.
Strict exit 5 marks an insufficient planning scenario.

This is not a power guarantee for the actual percentile bootstrap,
confounding, pretrend screen or dependent GSC traffic. A design effect
does not establish independence; do not estimate assumptions from the
post-intervention data or repeatedly optimize the protocol on outcomes.
The actual evaluator still requires all declared pairs. No writes or
automatic actions. See [normal-model simulation](../research/2026-12-10-experiment-power/README.md).

## Read-only experiment lifecycle inspection

```bash
lv24-seo report experiment-status --archive-dir experiments --protocol-sha256 PROTOCOL_SHA --strict --json
```

Reads one registered protocol and every matching result artifact (up to 32,
16 MB total, within a directory of at most 1024 entries). Exact names, hashes,
canonical result bytes, protocol/dataset, fixed windows, pair identities and
counts are checked. Corrupt artifacts fail closed. Results are ordered by
content digest, not by verdict or timestamp. No hypothesis or page URLs are
returned in the summary, but dataset and collection digests are exposed.
States are registered (no result), evaluated (one result), multiple_results.
Strict exit 5 for no result, multiple results or an inconclusive evaluation.
No chosen result, automatic intervention or outcome-based stopping.
Use a trusted quiescent archive; hashes do not establish completeness,
trusted time, provenance authenticity or recomputed statistical validity.
No DB, network or filesystem writes.

## Explicit terminal decision

Preview completion using every result digest from experiment-status:
```bash
lv24-seo report experiment-decide --archive-dir experiments --protocol-sha256 PROTOCOL_SHA --decision completed --reason review_finished --expected-result RESULT_SHA --json
```
Repeat --expected-result for every archived result. To commit the identical
decision, add --allow-write --decision-sha256 DECISION_SHA from the preview.
For a protocol without results, use --decision cancelled and one of
intervention_cancelled, data_unavailable or protocol_error; omit
--expected-result. Cancellation after evaluation is refused.
Completion is administrative, not a favorable verdict: inconclusive or
multiple evaluations remain strict-incomplete in experiment-status.
A single immutable decision-PROTOCOL_SHA.json binds the sorted inventory.
Identical decision retries are idempotent; another decision is refused.
The supported result archive writer refuses new writes (including retries)
after the terminal record exists. It shares a per-protocol exclusive file
lock with the terminal writer. A crash may leave a stale lock: inspect
the archive and establish that no writer is active before manual removal.
Do not run older writers or modify the archive externally. Status checks
detect terminal/inventory drift, but cannot prove authentic time or prevent
a malicious owner rewriting the entire archive. No DB updates, intervention,
outcome selection, trusted timestamp or external attestation.
