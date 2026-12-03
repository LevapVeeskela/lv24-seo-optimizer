# ADR-0017: Durable report delivery admission and reconciliation

Status: proposed, milestone 0.16 / R2.

The prior SMTP/Telegram delivery path held a SQLite write transaction across the remote
call and recorded only success. A crash or failed journal commit could lose the evidence
after a message left. Schema 12 adds distinct attempt IDs and one unresolved claim per
report kind/property/channel (including across periods, hashes, locale and force flags).
Commit pending before transport; transition to sent and update the legacy successful
send projection together. Transport failure, ambiguous acceptance, partial recipient
success or failed journal completion retains a pending/unknown claim. No automatic
expiry or replay. A failed admission never contacts transport. The service requires a
file-backed workspace ledger. Explicit only_on_change=false still permits a new attempt
after a known successful or safely failed previous attempt.

Operator reconciliation requires a positive attestation of the entire channel outcome,
stopped workers, an exact attempt ID, claim timestamp and expected status, plus a
nonsecret evidence reference. The audit fields and terminal state commit together;
confirmed_sent adds the legacy projection. A late completion cannot overwrite a
settled attempt. Neither reconciliation nor listing contacts providers.

Legacy successful sends stay readable. Direct send_email/send_telegram, no-store or
custom legacy deliver calls, older binaries, another workspace or a changed report
property are outside the guarantee. No recipient addresses or credentials are stored
in the attempt. A partial SMTP recipient result remains held until the operator
can establish the whole outcome. No exactly-once or automatic verification claim.
