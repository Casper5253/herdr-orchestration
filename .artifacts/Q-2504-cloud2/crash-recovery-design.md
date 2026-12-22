# Q-2504 crash-recovery design — cross-file crash safety, exact crash-point table and invariants

Correction to the transaction-fixtures report: the T2/T3 ordering substitution was asserted, not modeled. One lock does not make two writes atomic — the crash window between them is real. This report models it exactly. No code.

## 1. Committed-source identity anchors (traced)

- outbox record identity: per-record JSON + `id`; receipt evidence = per-transition `history` rows each with own `at`; per-id resolution follows newest transition (as established in the Q-2511 adapter trace)
- Q-2506 accepted incident identity: recipient `address`+`created_ms`+`session`+`turn` binding; `opened_at` never resets; terminal outcomes positive-only
- baseline store (proposed): pool-keyed rows keyed by verified epoch identity `resets_at`+Berlin date compound

## 2. Exact crash-point table

Order A = baseline-persist first, incident-open second (the proposed order). Order B = reverse. Crash point notation: ✂ = process death instant.

| # | Crash point | State after crash | Recovery semantics |
| --- | --- | --- | --- |
| C1 | Order A: ✂ between baseline write and incident open | baseline row shows crossing at T0; NO incident row exists | next reconcile re-evaluates: crossing still true, key absent → incident opened then. **No loss.** The crossing is re-derivable because the baseline row IS the durable intent. |
| C2 | Order B: ✂ between incident open and baseline write | incident pending; baseline row stale/absent | reconcile delivers the incident (incident store is self-sufficient for delivery); baseline writer re-evaluates and persists independently — converges because incident identity does not depend on baseline row content. Both orders converge — but for DIFFERENT reasons. |
| C3 | repeated send-before-receipt crashes: delivery attempt N, crash before marking receipt, N=1,2,3… | incident stays pending across crashes | receipt durability cannot be asserted before transport truth. **The at-most-one duplicate claim in T3 is WITHDRAWN as unsupported**: repeated crashes can produce N duplicate transports — one per attempt. Honest bound: duplicates are bounded by crash count, not by one. Mitigation available: outbox per-id newest-transition resolution means a delivered transition, once durably written, is visible to the next reconcile — so duplicates require crash INSIDE the transport-to-receipt-write window each time. Narrow but nonzero. Correct fixture: crash-in-window ×3 → up to 3 transports, and director-facing copy must carry the occurrence key so duplicates are humanly attributable. |
| C4 | lease expiry mid-transaction: holder stalls >60s, lock stolen mid-write-pair | second writer enters between the two writes | both writers may open the same incident key — the lease does NOT span reconciliation. Defense: the incident store itself must dedupe by key under its OWN serialized write (compare-and-append), making the incident store the final authority even when the outer lease fails. Lock-steal is then a performance anomaly, not a correctness hole — but only if incident-open is idempotent-by-key, which must be verified at integration. |
| C5 | epoch rollover with stale pending notice: crossing R1 keyed incident pending; identity rolls R1→R2 before delivery | incident R1-keyed pending; baseline now R2 | R1 incident continues its lifecycle to completion (the crossing was real when measured); NEVER re-keyed to R2; NEVER cancelled by rollover. New crossings evaluated under R2 keys only. Invariant: an open incident's key is immutable for its whole lifecycle. |

## 3. Recoverable durable intent + unknown outcome semantics

- **Durable intent**: the baseline crossing row is the intent record. Presence of `last_crossed` entry = intent to notify. Incident absence + intent present = pending work — reconcile completes it. This is the exact positive-unsent doctrine applied to pace.
- **Unknown outcome**: a delivery attempt whose receipt transition is absent is UNKNOWN — never retried blindly as failure, never assumed delivered. Reconcile treats unknown as pending-until-proof, consistent with the positive-unsent doctrine: `failed` requires provable pre-transport refusal; transport-uncertain outcomes escalate through the incident lifecycle rather than silent-retry. Practically: the retry decision must consult outbox per-id history before any re-send — a `delivered` transition found late suppresses the duplicate.
- **Degraded mode**: if the outbox history itself is unreadable, reconcile does nothing and surfaces integrity — fail-invisible is forbidden.

## 4. Invariants (numbered, testable at integration)

- I1: incident key immutability across epoch rollovers and process restarts.
- I2: baseline intent row is written before OR independently convergent with incident open — never neither.
- I3: duplicates bounded by crash count, and every duplicate is key-attributable in the audit trail.
- I4: unknown outcomes are never silently retried; re-send requires proof of non-delivery.
- I5: lock-steal cannot double-open a key — incident store idempotency is the final authority.
- I6: no write path outside the two-write pair can mutate either file (ownership boundary from the prior report).
