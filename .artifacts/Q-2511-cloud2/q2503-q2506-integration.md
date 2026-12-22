# Job 1 — Q-2503 + Q-2506 combined integration review (static only)

Reviewer: cloud worker pod2. No execution, no tests, no live. Both snapshots re-verified against published brief `98ddb9d42daad4e2f38d258ad871282b7cb5c06b` (digests match; same snapshots as the individual reviews in `d9679f911c75070f7c1ed45b876396a5ecad5e71`). Combined candidate reconstructed in disposable scratch: pristine base `4fd70044` + Q-2503 patch + Q-2506 patch applied in that order, then in reverse order for comparison.

## Verdict: PASS (static only) — the two candidates integrate cleanly in either order

## 1. Textual conflicts: none

The patches touch **zero overlapping files** (verified mechanically: Q-2503 touches 49 files, Q-2506 touches exactly `hx/team_stalls.py`, `hx/team_watch.py`, `tests/test_say_receipts.py`, `tests/test_team_stalls.py`, `tests/test_team_watch.py` — intersection empty). Both apply with zero rejects in either order, and the combined tree parses (`hx/coordinator.py`, `hx/team_stalls.py`, `hx/team_watch.py`, `hx/say.py`, `hx/say_routing.py` all valid). New files don't collide either (`hx/coordinator.py`, `tests/test_q2503_*`, `tests/test_q2506_*` are disjoint). This is the payoff of Q-2506's collision-avoidance discipline — it never touched policy/launcher/board/say-rename files.

## 2. Role resolution cross-path — coherent, one residual seam

- Q-2506 resolves the director through `watch_director_role` (`hx/team_stalls.py` L331-337): `policy.coordinator.role` first, fallback `context.lead_peer`. Q-2503's policy.json sets **both** keys to `sol-orch` (policy.json diff: `coordinator.role: sol-orch` and `context.lead_peer` renamed `astra` → `sol-orch`), so both lookup paths yield the same role post-integration — there is no divergence in any real deployment state.
- Divergence analysis for misconfiguration: Q-2503's canonical helper `coordinator.coordinator_role()` validates the label and falls back to `"sol-orch"`; Q-2506's copy returns `""` for an invalid label and never reaches the `lead_peer` fallback when `coordinator.role` is truthy-but-invalid — which fails closed (no recipient, incident stays pending) rather than misrouting. Safe direction; recommend but do not require switching Q-2506 to `coordinator.coordinator_role()` at integration time (one-line change, and the contract explicitly anticipated this hook: "report integration hook if canonical role helper changes").
- Transition window coherence verified: after Q-2503 deploys but before the lead relabels the live seat, `watch_director_role` returns `sol-orch`, no such member exists, and `canonical_watch_recipient` (`team_stalls.py` L344-369) returns None → incidents pend as `recipient-unverified` — fail closed, no cross-identity send, exactly matching Q-2503's no-duplicate-identity doctrine. After relabel the same incidents deliver without any state repair.
- Routing matrix compatibility: incident notices target `sol-orch`, which is in Q-2503's `known` set (`say_routing.py` L264) — no refusal. The pre-relabel hard refusal on verified `astra` seats never interferes because incidents never target `astra` once the policy carries `coordinator.role`; before Q-2503 lands, Q-2506 alone targets `astra` via `lead_peer` and astra is routable in the pre-rename matrix. Both orderings are behaviorally coherent.

## 3. Durable incident cross-paths — no interaction with Q-2503 state

The incident store (`team-incidents.json`) and the coordinator alias state (`coordinator-alias.json`) are disjoint files with disjoint lifecycles; nothing in Q-2503 reads or writes incident state and nothing in Q-2506 touches alias state. Q-2503's removal of the opencode-ownership replay binding in `_deliver` does not affect incident delivery, which uses `send_checked`/`say.notify` against freshly verified members. The alias window expiring mid-incident has no effect on incidents because incident targeting is by verified member identity, never by legacy name.

## 4. Missed old tests / semantic overlaps

- `tests/test_say_receipts.py` (+4/-1 in Q-2506) is untouched by Q-2503 — verified no overlap.
- Q-2506's updated fixtures use `dev-astra` as the director with an explicit fixture policy `{"lead_role": "lead", "context": {"lead_peer": "astra"}}` (`tests/test_team_stalls.py` L55-57, `test_team_watch.py` FakeController). These still pass post-integration because the fixture policy deliberately lacks the `coordinator` key (fallback path) — they pin pre-integration behavior and remain valid regression tests for the fallback. **Integration toil, not breakage**: after both land, the fixtures should be migrated to `sol-orch`/coordinator-key shape so the tested path matches production; until then the production-path coverage comes from `test_q2506_director_watch.py::test_the_canonical_coordinator_role_policy_controls_the_recipient`, which already uses the coordinator-key policy shape.
- Q-2503 deletes no test that Q-2506 relies on (fly-related deletions are disjoint from watch/stalls).
- `tests/test_team_watch_compaction.py` is untouched by both — peer-compaction behavior preserved end-to-end.

## 5. Combined-system behaviors worth one probe each

1. Director self-incident: the stall checker skips only the lead (`team_stalls.py` L542-544), so the coordinator's own seat can generate finish/stall incidents that notify the coordinator about itself — confirmed in combined tree; same finding as the individual Q-2506 review, unaffected by integration.
2. Alias-expiry observability: after the alias week ends, nothing in the watch/incident path reports expired-alias input failures (they surface in `say` only). Acceptable — but the lead's relabel verification should happen inside the window.
3. Escalation chain post-integration: director `sol-orch`, chief `lead` — distinct roles, so the degenerate chief==director path is impossible in the real policy. Verified by reading the combined policy.json.

## 6. Minimal order of integration and focused verification

Either order applies textually; recommended sequence for behavioral clarity:

1. **Land Q-2503 first** (it carries the policy rename everything else keys off). Focused run: `tests/test_q2503_coordinator_retire_flying.py`, then golden `test_q2013.py test_team_structure_v1.py test_hc_team_launcher.py test_devin_panes.py test_q2002_busy_minutes.py`.
2. **Lead relabel + `hx alias activate`** per the launcher instructions; verify `hx alias status` active.
3. **Land Q-2506**. Focused run: `tests/test_q2506_director_watch.py tests/test_team_watch.py tests/test_team_stalls.py tests/test_team_watch_compaction.py tests/test_say_receipts.py`.
4. **Combined integration probes** (fake host/clock, one sitting): finish incident wakes `dev-sol-orch` not `dev-astra`; 14:59 silence / 15:00 single chief escalation; resolution-before-15m yields zero escalation; director notice during the alias window does not depend on the alias at all (machine targeting is by member identity); pre-relabel incident pends `recipient-unverified` then delivers after relabel with no state repair; `hx say astra` inside the window still resolves while an unrelated incident workflow is in flight (no shared-state interference).
5. One full-suite run only when the coordinator schedules it, per both contracts.
