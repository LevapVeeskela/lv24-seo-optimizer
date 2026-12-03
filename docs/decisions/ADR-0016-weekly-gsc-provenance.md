# ADR-0016: Weekly GSC collection provenance

Status: proposed, milestone 0.16 / R1, R10, R11.

Weekly reports fetch four distinct observations (current/previous date totals and
current/previous query+page data). Persist each successfully fetched normalized response
immediately using the same dataset identity and immutable collection writer as explicit
GSC queries. Do not update the legacy daily/window projection. A later provider failure
does not roll back earlier observations; successful current rows remain usable without
inventing a previous baseline. Failed and unattempted slots are explicit. If persistence
fails, preserve available report values but mark collection evidence unavailable and
overall report incomplete. Never emit a collection ID before the commit.

The report object, JSON response and stored weekly snapshot link exact collection IDs,
dataset IDs, role, request window, dimensions, cap, observed count, coverage and fetched
time. The metadata contains no raw provider headers or credentials. This preserves the
existing 12 MCP contracts and does not require migration beyond schema 11. Backup and
restore verify byte-equal restored database payload and exact evidence links.

This is not a longitudinal analytics engine. A provider-limited response remains
provider-limited, missing rows do not imply zero, and a failed direct GSC request
does not create a successful collection. Independent failure ledger, retention,
query indexing and effective-aggregation-aware historical comparisons remain future work.
