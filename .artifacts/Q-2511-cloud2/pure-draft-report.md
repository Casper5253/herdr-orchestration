# Q-2511 pure draft — corrected core + observation adapter (draft, not review-ready)

Branch `cloud/q2511-pure-draft-pod2` on exact live `1f6b2412d338d114be7c084ae2f9bd0f29b9760f`. Two files only: `hx/builder_idle.py`, `tests/test_q2511_builder_idle.py`. Nothing else in the tree touched — no team_stalls/team_watch/board/policy/launchers/say edits, no live queries, no sends, no credentials, no Jotarium, no installs beyond the mandated locked venv, no activation.

**Test command**: `.artifacts/cloud-env/Q-2511/bin/python -m pytest tests/test_q2511_builder_idle.py -q` → **26 passed in 0.14s**. No other tests run; no full suite (per brief). cloud-env proof JSON is reported alongside this commit's SHA to sol2.

## What was corrected (job 1, against the first pure candidate and plan c94d590/06aeffb)

1. **Uncertain is never failure proof**: `classify_idle` now returns `unknown` ("delivery evidence uncertain; not proof of failure") for uncertain-only evidence; accessibility requires positive evidence — `refused`-prefixed outcome failure, verified admission/attach block, or positively unsent stuck pending. Covered by `test_uncertain_only_evidence_is_unknown_never_accessibility`, `test_positive_failure_evidence_establishes_accessibility`, adapter tests for uncertain/failed-without-refusal.
2. **Cause-specific recovery**: `_cause_recovered` — accessibility resolves only on positive fresh proof of reachability (a verified working turn counts; flags still present block it); routing resolves only on queue-state evidence (`assigned` True or `queued_eligible` False) — a bare working resumption never resolves it. Regression: `test_defect_resolution_is_cause_specific_not_any_working`.
3. **Unknown sustained idle gets a stable occurrence key when justified**: `_stable_key` pins a first-seen anchor only while fresh evidence keeps flowing (continuity justified); with no anchor and no fresh evidence there is deliberately no key (`test_unknown_without_any_anchor_or_fresh_evidence_has_no_key`); pins release when episodes end. Stale-evidence unknown idle ≥10m still notifies — anchored on `idle_since` (`test_stale_evidence_is_unknown_but_still_notifies_with_idle_anchor`), fixing the original silent-drop.
4. **Team-qualified identity everywhere**: rows carry team/role/name; occurrence keys `team:role:cause:anchor`; defect keys `team:role:cause`.
5. **No duplicated interval math**: `_working_minutes`/`_valid_interval` deleted entirely. `working_minutes` comes from the caller-supplied `busy_minutes.aggregate` seat row (`split_row.minutes`); coverage rows from `busy_minutes.load_evidence` drive honesty — state `unknown`/`incomplete`/missing yields `working_minutes: None` plus the exact coverage reason, never zero (`test_working_minutes_come_from_split_row_and_unknown_coverage_is_honest`).
6. **Valid old behavior preserved**: policy-driven builder set excluding the retired flying role, 10m inclusive boundary, per-episode-not-per-poll notice stability, no-work-is-never-a-defect, recurrence counts episodes not polls, resolution reopen on recurrence.

## What the adapter adds (job 2)

`build_observation(team, role, *, now, member, receipts, queue, coverage, split_row, idle_since, episode, freshness_seconds)` — pure function with TypedDict-documented inputs:

- **Binding discipline**: member must match team+role+exact team-qualified name (cross-team/misnamed input degrades to no evidence — tested); receipts must bind the exact member name and carry aware parseable timestamps — unbound, timeless, naive, or future receipts are dropped, not interpreted (tested).
- **Reachability is positive-only**: set True solely on a fresh delivered receipt or a verified working member with bound session; omitted otherwise — absence never implies anything (`test_adapter_unknown_when_no_reachability_evidence`).
- **idle_since is never derived** — not from receipts, not from intervals, not from any unrelated event (`test_adapter_never_derives_idle_since_from_receipts`); callers pass watcher transition evidence, mirroring the Q-2506 finish-incident pattern.
- **Current observation vs durable occurrence key are separate**: `build_observation` emits the instantaneous evidence; `occurrence_key` is computed in assessment/tracking from episode anchors only.
- **Redaction enforced by construction and test**: rows carry outcome metadata, paths, timestamps only — `test_adapter_rows_carry_no_message_text_or_rules_content` injects body/text/rules into a receipt and asserts none survive into observation or assessment rows. No rules content is read or regenerated; Q-2510 path-only standing-rule semantics untouched.

## Limitations (draft status, per brief)

- Pure draft pending the combined-base local gate — not review-ready. `BuilderIdleTracker` is deliberately process-memory: durable delivery/escalation belongs to the Q-2506 incident machinery at integration, not here.
- `evidence_max_age_seconds` (2min default) governs hand-built/deferred observations; adapter-produced rows are current by construction because the member read happens at observation time — integration must keep that pairing (build and assess in the same poll).
- `devin-cloud` seats: coverage `unknown` propagates honestly but no cloud-side working time exists — board integration must render unknown, not zero.
- The accessibility recovery semantics treat verified working as proof of reachability; if Sol2 wants working seats to be able to hold an accessibility defect (busy-refusal nuance), that is a one-line policy decision in `_cause_recovered`.

## Integration hooks (for the combined gate)

1. Open `"idle"`-kind Q-2506 incidents keyed by `occurrence_key` when `notify_director` fires — the incident machine supplies durability, once-only delivery and 15m chief escalation; the tracker then only classifies.
2. Feed `split_row`/`coverage` per seat from `busy_minutes.aggregate`/`load_evidence` in the same poll; feed `queue` counts from ledger open/assigned state; feed `receipts` pre-redacted from `say_outbox` records of messages targeting the builder.
3. Board rows are already content-free; `_v1_hierarchy` can attach them per pod seat without further shaping.

## HOLD corrections (incremental, brief 6728594)

**Job 1 — adapter evidence binding** (13 new regression tests, each demonstrating the adverse case before the fix):

1. Working-without-session is never positive: the adapter now emits a member-reported `working` status only when the member carries a session identity; unproven working degrades to unknown and can never trigger verified-positive recovery.
2. Session-generation binding: receipts carry the destination `session_id` that exists in live outbox records; receipts not matching the member's current session (replaced generation) or unbindable (member has no session) are dropped entirely — they prove nothing about the current generation.
3. Refusal currency: a `failed`+`refused` receipt counts as accessibility evidence only when fresh (within the window) AND not superseded by any newer delivery to the same member; stale or superseded refusals are history. An unrelated newer receipt does not refresh an old refusal — failure evidence ages by its own timestamp.
4. Stuck pending is current unresolved proof by construction (a still-pending record is a present condition) and is deliberately not superseded by newer deliveries — the message remains provably unsent.
5. Queue facts now require their own bound freshness: an aware `at` within the window plus matching `team` when supplied — stale, untimed or foreign queue evidence yields honest unknown, never phantom routing/no-work.
6. Coverage must bind the exact seat; foreign coverage dropped. State is allowlisted — only the real `complete` state publishes minutes; missing/unknown/incomplete/malformed/invented states all yield unknown minutes, never zero (in both adapter and direct assessment).

**Job 2 — occurrence and classification logic**:

1. Occurrence keys are now cause-independent (`team:role:anchor`): one sustained idle episode earns exactly one director notice even across unknown → routing → accessibility transitions, while cause-specific defect keys (`team:role:cause`) keep independent lifecycles and resolution. A later distinct episode earns a new notice.
2. Restart stability: pinned anchors are evidence-derived only (first fresh `evidence_at`), never wall-clock — replaying identical evidence after a restart reproduces identical keys, and episodes with no evidence anchor mint no key at all.
3. Assigned-but-idle is honest unknown ("assigned eligible work present but builder idle; cause not provable"), no longer mislabeled no-work.

**Results**: `.artifacts/cloud-env/Q-2511/bin/python -m pytest tests/test_q2511_builder_idle.py -q` → **42 passed**. No other tests run. Files unchanged beyond the two permitted plus this report.

**Remaining integration dependencies** (unchanged in kind, refined in detail): producers must (a) pass the outbox record `session_id` through into receipts — it exists in the live schema and is mandatory for binding; (b) stamp queue fact bundles with the ledger read time; (c) pass coverage rows with their `seat` field intact; (d) supply watcher `idle_since`/episode transitions for restart-durable episode identity — pinned keys are restart-stable only for evidence replay, so durable notice dedupe still belongs to the Q-2506 incident store at the combined gate.
