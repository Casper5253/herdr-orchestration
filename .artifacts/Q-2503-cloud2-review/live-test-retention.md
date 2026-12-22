# Q-2503 live-test retention audit — deleted tests classified against exact live source

Method: each test's binding traced by imports and exercised API. Decisive structural fact: ALL nine files import `hx.fly` — the 68KB module implementing flying-seat allocation ownership (`_ownership` L245), notice intents with positive-unsent doctrine (`_positive_unsent` L358, `_send_notice` L399), proof verdicts (`_proof_verdict` L420) and lifecycle fencing. Q-2503 retires that module ENTIRELY; there is no surviving allocation-claim machinery in the tree for these tests to migrate to unchanged. Classification therefore separates (a) tests of retired APIs — legitimately deleted, (b) GENERIC doctrines they uniquely pin that must be re-pinned against whatever replaces ownership (or explicitly accepted as retired-with-the-seat).

## Per-file verdicts

### test_q2043.py (507 lines, 21 tests) — MIXED, doctrine-heavy
All tests exercise `fly` allocation/release notice machinery — retired API surface. BUT the file is the tree's densest encoding of the positive-unsent/replay-safety doctrine:
- GENERIC invariants uniquely pinned here: uncertain-never-replayed-as-new-intent (release+allocation variants), positive-no-attempt retry-once, uncertain reconciles ONLY with matching late proof, replaced-identity-cannot-retry-even-known-no-attempt (allocator AND holder), late-proof fenced to old lifecycle, notifier-exception-is-uncertain-not-safe-retry, concurrent one-transport, lifecycle uniqueness/linkage, durable-intent-before-transport. These doctrines are NOT specific to flying — they are the correctness contract for ANY once-only durable-notice machinery, including the Q-2506 incident store now being integrated.
- Flying-only: `test_astra_pod2_allocation_does_not_route_release_to_opus`, `test_sol2_release_can_reach_opus_only_for_exact_verified_pod2_ownership` (pod-role routing of the retired seat), opus-pod2 allocation recipient tests.
- VERDICT: file deletable with the seat ONLY IF the incident-store integration re-pins the doctrine set: uncertain-never-replay, replaced-identity-no-retry, lifecycle fencing, concurrent-one-transport, durable-intent-before-transport. Where retained coverage exists: outbox per-id resolution tests cover receipt resolution but NOT lifecycle-fencing or identity-replacement-retry. Gap = real.
### test_q2045.py (227 lines, 10 tests) — MIXED
- GENERIC: naked-id-not-delivery-proof, replacement-session-cannot-use-idempotence, fully-bound-dict-still-requires-verified-proof-authority, legacy-claim-explicit-verified-reclaim, provider-session-evidence-required — all doctrine.
- Flying-only: `test_replacement_session_cannot_use_flying_seat_route_or_replay_ownership` — explicitly flying-route bound.
- Same verdict pattern as q2043: doctrine must re-anchor in surviving machinery or the loss is accepted explicitly.
### test_q2155_allocate_advisory.py (377 lines, 20 tests) — MOSTLY GENERIC-GRADER, highest retention value
Pins composer-state transport gating (busy/idle/ambiguous/popup/draft-preservation/placeholder semantics) and generation-race fencing (`test_receiver_generation_pid_session_turn_or_status_race_gets_no_transport`) — these are SCREEN-STATE and GENERATION-BINDING invariants applicable to ANY advisory-send machinery, not the flying seat per se. `test_ambiguous_transport_is_uncertain_and_never_replayed`, `test_lifecycle_claim_during_transport_is_uncertain_and_never_replayed`, concurrent-at-most-one-transport — pure doctrine. If allocate-advisory itself retires with the seat, most value is lost UNLESS incident delivery reuses composer-state gating. FLAG for Sol2: this file's grader semantics (busy composer never touched, drafts byte-preserved) may deserve a generic home regardless of the seat.
### test_q2372_file_release.py + test_q2377_file_release.py (560 lines, 28 tests) — file-mode lifecycle, mixed
The file-release/inbox machinery is a MODE of the flying allocation lifecycle — it retires with the seat. GENERIC doctrines pinned: atomic-once release, exact-id reconciliation fencing, malformed-mode fail-closed, stale-id-never-closes-fresh-claim, wrong-proof-never-mutates, mode-mutation-fails-closed. These are fail-closed-validation invariants that apply to any future claim system. Flying-only: allocation-mode threading itself.
### test_q2411_recover.py (268 lines, 12 tests) — recovery authority, mixed
GENERIC: lead-role-verification invariants (`test_name_or_allocator_does_not_confer_lead_role`, `test_policy_override_cannot_turn_an_astra_terminal_into_lead`, `test_untrusted_or_unbound_lead_cannot_recover`) — these pin VERIFIED-LEAD authority semantics that survive in say/override paths regardless of the seat; coverage of the same doctrine exists partially in say tests but the negative-case density here is unique. Flying-only: the recovery-of-flying-claims mechanics.
### test_q2446_orphaned_claim.py + test_q2457_finished_terminal.py (508 lines, 29 tests) — terminal-absence-proof doctrine, GENERIC-LEANING
These pin the absence/finished-proof discipline: structured-host-error-required, malformed-not-absence, roster-absence-not-proof, reappearance-during-recheck-refuses, time-of-check races, duplicate-identity-ambiguity, exact-binding generation semantics (created_ms/finished_ms, reused-address-new-generation). This is the STRONGEST generic doctrine set in the deleted batch — absence-proof-before-mutation is exactly what terminal-state incident reconciliation needs. Almost nothing here is flying-specific except the claim being recovered. HIGH retention value as doctrine.
### test_release_inbox.py (97 lines, 5 tests) — small, mixed
`test_file_release_is_atomic_and_never_touches_a_composer` — generic atomicity+composer-safety. `test_inbox_never_reconciles_uncertain_release` — doctrine. Others flying/inbox-specific.

## Summary table

| File | Retired-API share | Generic doctrine uniquely at risk |
| --- | --- | --- |
| q2043 | ~40% | positive-unsent replay safety, lifecycle fencing, one-transport concurrency |
| q2045 | ~30% | proof-authority, identity-replacement idempotence denial |
| q2155 | ~25% | composer-state gating, generation-race fencing, draft preservation |
| q2372/q2377 | ~60% | fail-closed mode validation, exact-id fencing |
| q2411 | ~50% | verified-lead negative-case density |
| q2446/q2457 | ~20% | absence/finished-proof discipline — highest generic value |
| release_inbox | ~60% | atomic-release-never-touches-composer |

## Required integration decision (for the combined gate owner)

Deleting the files is correct — they cannot pass without fly.py. But the doctrine clusters above must either (a) be re-pinned against the Q-2506 incident lifecycle in NEW tests at integration time (recommended minimum: uncertain-replay, replaced-identity-no-retry, lifecycle fencing, concurrent-one-transport, absence-proof-before-mutation), or (b) be explicitly accepted as retired-with-the-seat in the integration commit message. Silent loss is the only unacceptable outcome.
