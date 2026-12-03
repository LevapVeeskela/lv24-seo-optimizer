# ADR-0015: Origin-aware joins and explicit report evidence boundaries

Status: proposed, milestone 0.16 / R4, R7, R8.

Page identities preserve HTTP(S) scheme, hostname, nondefault port, path and query. Relative
observations without verified origin remain source-scoped and cannot silently join across
providers. A verified single-origin Metrika counter may explicitly set page_origin; never
derive it from the project base URL or the apparent set of GSC rows. Absolute observations
retain their own origin. Fragments are excluded from HTTP resource identity; canonical and
redirect relationships are not used as aliases. No global canonical graph or historical
migration. Unknown-origin counts remain aggregated by source/path, not asserted to represent
a unique physical page.

CWV keeps the worst current p75 as severity, but comparison maxima both use the rows with
a valid previous p75. Expose comparison_p75 and label partial-cohort delta in the renderers.
No invented historical baseline, percentile averaging, or claim about individual-page change
from the difference between cohort maxima.

Issue coverage is a bounded observation: fetch up to 201 open stored rows and expose at most
200. Status observed/capped/unavailable and observed/minimum_total are explicit; capped
counts are incomplete and minimum_total is a lower bound. A read failure or missing ledger
sets unavailable and makes overall report incomplete. No zero-site-issue claim, even if
a successful stored query returns zero. No schema migration or external provider mutation.
