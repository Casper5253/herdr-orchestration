# Q-2504 transaction fixtures — durable state writers, lock scope, atomic transaction design

Source-verified mechanisms on exact live `1f6b241`. Q-2503/Q-2506 integration remains prerequisite.

## 1. Existing durable writers and their exact concurrency semantics

| Writer | Mechanism | Scope/gap |
| --- | --- | --- |
| ledger mutations | `LeaseLock` O_EXCL lock file with 60s stale expiry (ledger.py L364); `DualLock` stable-order multi-lock for repo+shared leases (L378) — genuine read-modify-write serialization | correct reference implementation; lock ordering documented |
| outbox record writes | tmp+`os.replace` atomic (say_outbox L70-76); per-record claim files via `os.open(O_CREAT\|O_EXCL)` (L362-365) — atomic CREATE-as-lock per record | claim serializes per-record operations; NO cross-record transaction exists |
| team-stalls state | tmp+os.replace (team_stalls L134-139) | atomic replace but NO read-modify-write serialization — two pollers lose entries (the brief's exact concern confirmed in-source) |
| stalls.log / audit lines | O_APPEND line writes | append-safe; unordered across writers |

**Explicit lock-scope trace**: LeaseLock serializes only callers who take it — nothing in team_stalls takes it; outbox claims are per-record not per-sender or per-target; no lock spans (read state → decide → write state → send) as one transaction anywhere in the tree today. Atomic replace alone is confirmed insufficient for concurrent read-modify-write — matches the brief's warning exactly.

## 2. Narrowly-scoped transaction fixtures

Fixed clock `T0 = 2026-12-22T12:00:00Z`. Occurrence keys per the decision-table report. "Persist" = atomic replace; "lock" = LeaseLock per pool.

| # | Fixture | Exact expected durable rows |
| --- | --- | --- |
| T1 | threshold crossing, happy path: lock acquired, sample 81% measured, no prior key | baseline row updated `last_crossed.w80=T0`; incident open `{key:"dev:pace:codex:weekly80:R1", opened_at:T0, state:"pending"}`; both writes inside ONE lock hold — no interleaving visible to any reader |
| T2 | crash after persist before send: process dies between state write and incident delivery | on reconcile: incident row exists state pending → delivery resumes; NO second opening; baseline row not rewritten; exactly one notice ever delivered |
| T3 | send before receipt durability inversion: delivery attempt succeeds but reconcile crashes before marking | incident still pending next reconcile → ONE re-attempt maximum; dedupe key prevents new incident; documented residual: at-most-one duplicate transport under crash-in-window (inherent two-phase truth, must be in director docs) |
| T4 | retry storm: same crossing observed 5 polls running | lock-serialized check `key exists` → 4 no-ops; durable rows unchanged after first |
| T5 | concurrent writers: pollers A+B same pool same instant | one acquires lease, other waits or skips (lease timeout behavior per existing semantics); exactly one opener; loser's re-read sees key and stands down |
| T6 | stale identity: incident pending to director address X; role migration/replacement happens before delivery | recipient re-resolved at reconcile through canonical mapping; delivery to NEW identity or pends `recipient-unverified`; NEVER delivered to stale X |
| T7 | stale sample crossing new threshold: sample tag stale/unknown with value 95% | NO evaluation at all — untrusted samples cannot cross thresholds; rows untouched |
| T8 | measured sample crossing while incident already terminal (delivered) same key | nothing — terminal incidents never reopen within one epoch |
| T9 | verified lead override: verified lead + reason + record id pre-generated | audit line `{at, record_id, gate:"pace", reason, sender}` appended BEFORE outbox write; record carries override metadata; ordering provable by row content |
| T10 | override crash between audit append and record write | orphan audit row with record_id that never exists — explainable by design; reconcile does not retry (no record); audit is intent-log |
| T11 | epoch rollover while incident open: identity R1→R2 mid-escalation | R1-keyed incidents complete their escalation lifecycle undisturbed (the crossing happened); NO new incidents until R2 crossings; keys never merge |

## 3. Ownership boundaries for future integration

- **Baseline store writer** owns: pool-keyed rows, crossing detection, epoch transitions. Takes pool LeaseLock for every read-modify-write. Never sends anything.
- **Incident store** (Q-2506 machinery) owns: occurrence-key dedupe, delivery, escalation, recipient verification. The baseline writer only OPENS incidents; reconciliation/delivery is never its job.
- **Outbox layer** owns: transport, claims, receipts. Unchanged — control/report and user-originated semantics fully preserved; no new gates on those paths.
- **Audit log** owns: override intent lines. Append-only, no locking needed beyond O_APPEND (multi-writer line interleave safety of POSIX append writes small enough rows — same posture as stalls.log).
- Explicit NON-owner: the pace calculator (`pace.py`) — stays pure point-in-time computation, never gains state.

## 4. Gaps confirmed in-source (integration must close)

1. team_stalls-style state has no lease — the baseline writer MUST NOT copy that pattern; LeaseLock-per-pool is required.
2. No existing cross-file transaction primitive — the threshold persist + incident open pair is two writes; ordering rule (state first, incident second, reconcile converges) substitutes for a true transaction, with T2/T3 fixtures pinning the exact crash semantics.
3. LeaseLock stale expiry 60s means a stalled lock-holder can be overtaken — fixtures must include lock-steal behavior verification at integration (not designed here — existing semantics inherited).
