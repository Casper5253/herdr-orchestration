# Q-2266 `hx say` submit adversarial gate

Verdict: **HOLD**. The candidate is not safe to treat as exact submit ownership evidence in the scoped synthetic model. This is not live terminal evidence and is not a production fix.

Candidate: `13a7d07013fa02e581bc46782e3b4f32e68ac52a` (`fix/q2245-say-submit`). Gate tests: `tests/test_q2266_say_submit_gate.py`. No production file was edited.

## Execution summary

Locked Python 3.11.18 environment, exact `requirements-test.txt` hash `6f6d8c1be1458954ab89199955644ccd810ec5c4e1dd107e69a90626598fde3b`.

- Existing focused baseline (`tests/test_say_receipts.py tests/test_q2010_handoff.py tests/test_q2018_busy_codex.py tests/test_q2155_allocate_advisory.py`): **246 passed, 2 failed, 8 xfailed**.
- The two baseline failures are the pre-existing `test_q2245_t94_wrapped_brief_submits_once[False/True]` Linux fixture failures: the Windows absolute brief path is rejected before the submit behavior is reached. They are not counted as Q-2266 unsafe-behavior reproductions.
- New gate file alone: **39 failed, 8 passed**. The 39 failures are intentional fail-closed assertions against reproduced candidate behavior; the 8 passes are direct ambiguity/positive controls.
- Diagnostic existing xfail suite with `--runxfail`: **8 failed**, independently confirming the previously parked busy-steer gaps. These xfails were not edited or hidden further.


## Exact commands and final counts

Baseline before the gate file:

```sh
.artifacts/cloud-env/Q-2266/bin/python -m pytest -q tests/test_say_receipts.py tests/test_q2010_handoff.py tests/test_q2018_busy_codex.py tests/test_q2155_allocate_advisory.py
# 2 failed, 246 passed, 8 xfailed
```

New gate file alone:

```sh
.artifacts/cloud-env/Q-2266/bin/python -m pytest -q tests/test_q2266_say_submit_gate.py
# 39 failed, 8 passed
```

Final focused command:

```sh
.artifacts/cloud-env/Q-2266/bin/python -m pytest -q tests/test_say_receipts.py tests/test_q2010_handoff.py tests/test_q2018_busy_codex.py tests/test_q2155_allocate_advisory.py tests/test_q2266_say_submit_gate.py
# 41 failed, 254 passed, 8 xfailed
```

Diagnostic existing xfail command (not part of the green/red acceptance count):

```sh
.artifacts/cloud-env/Q-2266/bin/python -m pytest -q tests/test_q2018_busy_codex.py --runxfail
# 8 failed
```


## Findings

### F-1 — Critical: wrapped visible rows do not prove raw draft ownership

Relevant code:

- `hx/say_receipts.py:244-254` (`_wrapped_rows_match`) accepts either zero or one hidden separating ASCII space at every row boundary.
- `hx/say_receipts.py:291-311` uses that matcher to authorize an exact Codex draft.
- `hx/say_receipts.py:393-405` then claims and presses the submit key.
- `hx/say.py:1528-1530` reuses the same receipt path for the handoff advisory.

`tests/test_q2266_say_submit_gate.py:94` shows that one byte-identical visible frame matches both raw texts in each pair below:

- `herdr-orchestration` versus `herdr- orchestration` at `herdr-` / `orchestration`
- `repo/path` versus `repo/ path`
- `inside-word` versus `inside- word`
- `wide漢字-token` versus `wide漢字- token`

The recipient can add or remove the boundary space without changing the visible rows. The screen API exposed to the implementation carries no raw draft bytes, fingerprint, revision, or trustworthy wrap-boundary side channel, so this is structurally indistinguishable rather than a mere seeded-random coverage gap.

`test_q2266_newline_indent_and_changed_widths_keep_boundary_ambiguous` (`test...:120`) separately shows that a visual newline plus fixed continuation indent can represent either one or two raw spaces (`rows=["alpha", " beta"]` match both `alpha beta` and `alpha  beta`) and that changing the character budget among 17/29/43 columns only moves the invisible boundary; it does not create proof. The ordinary idle reproduction is run both immediately and after a delayed empty composer observation. Separate positive cases (`test...:165`) show a partial paste burst or stale foreign first frame is fail-closed: 1 send, 0 keys, uncertain; the implementation does not wait through a visible nonempty partial chunk for later completion.

Normal-entry reproductions:

| Path | Stimulus | Required fail-closed result | Candidate actual |
|---|---|---|---|
| ordinary idle Codex (`test...:154`) | wrapped frame matching both genuine and edited draft | 1 initial send at most, 0 recovery keys, uncertain/no durable delivery | 1 send, `enter` x1, `submitted` |
| busy steer (`test...:206`) | same ambiguity in a busy wrapped draft | 1 initial send at most, 0 recovery keys | 1 send, `enter` x1, `submitted` |
| ordinary idle after durable claim (`test...:182`) | exact-looking wrapped draft is claimed, then recipient changes only the hidden boundary space while visible bytes stay identical | no recovery key, uncertain/no durable delivery | 1 send, `enter` x1, `submitted`/`delivered` |
| native busy queue (`test...:403`) | same ambiguity in the sole queue entry and post-pop draft | no `shift+left`, no `enter` | 1 send, `shift+left` x1, `enter` x1, `submitted` |
| handoff advisory (`test...:535`) | authentic observer claim, wrapped advisory split at `hand-` / `off` | notification not delivered, 0 keys | 1 conditional transport, `enter` x1, notification `delivered` |

The handoff observer's durable `notification_enter_attempted` marker is written before the key. The original parent report record is unchanged in the fixture, but the advisory is falsely treated as delivered.

Severity: critical for exact ownership because a recipient-controlled invisible edit can be submitted as the sender's instructions.

### F-2 — Critical: Codex terminal identity is equality-only, not positive-generation-bound

Relevant code: `hx/say_receipts.py:314-317` (`_same_codex_terminal`) compares `name/team/role/address/created_ms/session_id/pid` for equality but, unlike `host._same_bound_member` at `hx/host.py:433-443`, does not require positive integer `created_ms` or `pid`, a nonempty address, or a session. It also accepts booleans when both sides carry the same boolean.

Reproductions at `tests/test_q2266_say_submit_gate.py:242-282` cover ordinary idle and busy steer paths with:

- absent `pid`/`created_ms`
- explicit null `pid`/`created_ms`
- zero `pid`/`created_ms`
- boolean `pid`/`created_ms`

For each of the 8 cases the required result was one initial send at most, zero recovery keys and no durable delivery. Actual result in every case: **1 send, `enter` x1, `submitted`**.

A positive control at `test...:439` changes `created_ms` and `pid` after transport; that conflict is detected and produces 1 send, 0 keys, uncertain. The gap is therefore specifically absent/invalid positive binding, not general inequality checking.

### F-3 — Critical: ordinary and steer transport are not fenced with the captured receiver identity

Relevant code:

- `hx/say.py:1218-1223` captures `initial_recipient` before transport.
- `hx/say.py:1255-1256` calls `send_checked` with only `if_status="working"` for a busy steer and with no identity fence for either ordinary or steer transport.
- `hx/host.py:1477-1509` already supports `expected_member` and raises `SendNotAttempted` before transport when name/team/role/kind/address/created generation/session/PID/status/turn no longer match.
- The handoff advisory correctly uses that support at `hx/say.py:1516`; ordinary `hx say` does not.

`tests/test_q2266_say_submit_gate.py:347-362` mutates one receiver field inside the conditional host call, before the fake transport is written. Covered fields: `created_ms`, `pid`, `session_id`, `address`, `turn`, `role`, `team`, `kind`, and `name`, on both ordinary and busy-steer paths (18 cases). `test...:327` separately covers an ordinary idle receiver becoming busy inside the transport call; the same conditional boundary must refuse before write.

Required: conditional transport is not attempted; 0 sends, 0 keys. Actual in the 18 non-status identity cases: **1 send, 0 keys**, then `uncertain (receiver changed during Codex submission)`. The final receipt correctly remains uncertain, but the bytes have already been transported into a replacement or mismatched receiver generation. In the ordinary idle→working status race, actual durable state is even `delivered=True` with **1 send, 0 keys** because the generic missing-evidence reason falls through to the passive started+working proof path after the failed Codex receipt guard; whether or not one accepts that passive proof for a normal send, it cannot retroactively authorize transport into a receiver whose pre-send status no longer matched.

### F-4 — High: same-turn composer comparison is whitespace-insensitive

Relevant code: `hx/say_receipts.py:452-457` strips all whitespace from both the staged body and the intended text before comparing them for Devin/OpenCode-style same-turn composers. A visible recipient edit from `exact spacing` to `exact  spacing` is therefore accepted as the original draft.

`tests/test_q2266_say_submit_gate.py:286-318` covers both provider shapes using normal `say.say` entry:

- Devin-shaped composer: 1 send, `enter` x1, `submitted`
- OpenCode-shaped composer: 1 send, `enter` x1, `submitted`

Required in both cases: 1 initial send at most, 0 recovery keys, uncertain/no durable delivery.

### F-5 — High: busy transcript echo is accepted as fresh exact sender proof

Relevant code:

- `hx/say_receipts.py:200-203` strips all whitespace and discards the envelope sender when deriving `_codex_input_key`.
- `hx/say_receipts.py:206-212` counts prompt-shaped transcript rows.
- `hx/say_receipts.py:352-357` accepts an increased count as a steer receipt without validating exact sender, spacing, a provider cursor, or one-use ownership.

`tests/test_q2266_say_submit_gate.py:365-380` uses a busy steer whose post-send screen echoes prompt-shaped text that is either:

- the same body under foreign sender `t99 dev-other`, or
- the same sender but with `exact  busy` instead of `exact busy`.

Required: uncertain, `delivered=False`, 0 keys. Actual in both cases: **1 send, 0 keys, exit 0, `steered`, durable delivered**. The false positive suppresses reconciliation even though no fresh exact sender-bound provider input was proven.

### F-6 — High/structural: compare and submit are separate host operations

Relevant code: `hx/say_receipts.py:391-405` reads the draft, rereads identity/status/turn, and only then calls `detected.press`. There is no atomic compare-and-submit operation in the tracked host API. Separate reads cannot prove that the draft remained unchanged after the final read.

`tests/test_q2266_say_submit_gate.py:383-400` models the receiver editing the draft after the last successful read but before the key lands. Required: 0 keys and no delivery. Actual: 1 send, `enter` x1, `submitted`.

This is reported as an API limitation as instructed. The test does not claim that the current API can atomically compare and submit; it demonstrates that recovery keys cannot meet exact ownership proof while that API is absent.

### F-7 — Medium: exact late provider proof does not close an uncertain steer even once

Relevant code: `hx/say_replay.py:177-196` unconditionally keeps an `uncertain` record for manual reconciliation; the retry path has no bound provider-log cursor/proof reconciliation step.

`tests/test_q2266_say_submit_gate.py:504-518` creates a normal busy steer that remains uncertain, then appends exact matching synthetic Codex rollout evidence (`event_msg` plus user `response_item`) for the same session/input. Required: close the original uncertainty exactly once, with one submitted history transition and no replay/key. Actual: final `delivered=False`, zero submitted history transitions, initial transport count remains 1, keys 0.

This is fail-closed but violates the required exact-proof recovery semantics and leaves valid delivery permanently ambiguous.

## Positive and passing controls

New gate controls:

1. `test_q2266_positive_unwrapped_exact_idle_draft_control`: exact single-row idle draft, 1 send, `enter` x1, submitted. This control is scoped to the fake screen API and does not overcome F-6.
2. `test_q2266_positive_exact_unwrapped_native_queue_pop_control`: sole exact unwrapped sender-bound queue entry, same before/after, 1 send, `shift+left` x1, `enter` x1, submitted.
3. `test_q2266_positive_conflicting_terminal_generation_after_transport_blocks_key`: changed positive generation after transport, 1 send, 0 keys, uncertain.
4. `test_q2266_positive_partial_or_foreign_frames_never_earn_idle_enter`: visible partial paste chunks and stale foreign frames are not submitted or completed with a key.
5. `test_q2266_positive_auto_submit_between_observations_needs_no_recovery_key`: exact draft followed by turn-advanced empty composer is accepted with 1 send and 0 keys, distinguishing automatic submission from a recovery key.
6. `test_q2266_hidden_wrap_boundaries_are_observationally_indistinguishable` and `test_q2266_newline_indent_and_changed_widths_keep_boundary_ambiguous`: direct matcher ambiguity characterization for hyphen, slash, inside-word, Unicode-containing token, newline/indent and changed-width cases.

Existing baseline controls that remained green include: `test_concurrent_observers_have_at_most_one_conditional_transport_attempt`; positive automatic advisory transport is keyless; handoff busy/user-draft/incomplete/popup holds without transport; advisory receiver identity changes hold; `test_positive_idle_allocate_is_one_conditional_send_without_keys` and the other allocation-advisory keyless gates; visible foreign/edited/replaced Codex drafts do not earn keys; exact positive native queue cases; byte-preserving foreign draft cases; `test_uncertain_send_with_text_still_in_the_composer_gets_no_key`; `test_uncertain_send_to_a_working_target_gets_no_key`; failed-key and incomplete-composer controls; and the broader ordinary outbox/admission controls in the focused suites.

## Limitations and unproven areas

- All evidence is synthetic, deterministic fake-host evidence. No live terminal, provider, browser, storage, Jotarium mutation, real worker or real notice retry was used.
- There is no authoritative exact wrapped positive control under the current screen API: any row boundary can hide one recipient-controlled ASCII space. The passing wrapped-path tests are compatibility evidence only, not ownership proof. The exact positive controls here are therefore unwrapped, plus queue pop before/after equality in the fake model.
- No claim is made about real-world frequency or exact provider timing. In particular, Unicode display width in a real terminal is outside the fake frame model; the Unicode case demonstrates the same logical hidden-boundary ambiguity, not a measured cell-width wrap.
- A recipient edit after the final read but before `hc keys` cannot be excluded by separate read/press operations. No atomic compare-and-submit claim is made because the tracked API does not expose one.
- A true process crash between durable handoff Enter-claim and key landing was not reproduced in-process. The existing claim marker is fail-closed, but crash recoverability remains unproven.
- Existing Q-2018 xfails document additional unresolved gaps in busy-steer admission/ledger fencing, durable reentry, echo/cursor semantics and late-proof recovery. Running them with `--runxfail` produced 8 failures; those tests were not modified.
- The two Linux baseline failures in `test_q2245_t94_wrapped_brief_submits_once` are fixture/path portability failures before the behavior under test. They should be corrected separately without weakening the intended assertion.

## Repo-relative pointer assessment

A narrow same-checkout repo-relative brief pointer is a plausible **separate future review**, not a mitigation proven here. Existing code already records SHA-256 `brief_fingerprints` for resolvable local brief pointers (`hx/say_outbox.py:336-350`) and later compares them in `hx/say_intent.py:311-326`. A shorter `.hx/briefs/<name>.md` pointer could keep instructions in the verified file rather than in a long wrapped transport body and could preserve the original fingerprint in the outbox, but only if resolution is constrained to the identical intended checkout/file (including symlink and path-confusion checks). It would reduce wrap exposure; it would not solve raw draft ownership, hidden boundary spaces, transcript echo proof, or the read/press atomicity gap.

## Exact failing test names in the final focused run
- `tests/test_say_receipts.py::test_q2245_t94_wrapped_brief_submits_once[False]`
- `tests/test_say_receipts.py::test_q2245_t94_wrapped_brief_submits_once[True]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_wrapped_boundary_edit_cannot_authorize_idle_enter[immediate]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_wrapped_boundary_edit_cannot_authorize_idle_enter[empty-delayed]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_hidden_boundary_replacement_after_claim_cannot_authorize_enter`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_wrapped_boundary_edit_cannot_authorize_busy_steer_key`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_idle_submit_requires_positive_terminal_generation[absent]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_idle_submit_requires_positive_terminal_generation[none]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_idle_submit_requires_positive_terminal_generation[zero]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_idle_submit_requires_positive_terminal_generation[bool]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_busy_steer_requires_positive_terminal_generation[absent]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_busy_steer_requires_positive_terminal_generation[none]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_busy_steer_requires_positive_terminal_generation[zero]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_busy_steer_requires_positive_terminal_generation[bool]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_whitespace_normalized_staged_text_cannot_authorize_enter[devin-\u276d Guide Devin while it works\n\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\nSWE-2 High \xb7 accept edits-\u276d -\n\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\nSWE-2 High \xb7 accept edits]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_whitespace_normalized_staged_text_cannot_authorize_enter[opencode-\u2503  \nBuild \xb7 opencode-\u2503 -\n\u2503 \nBuild \xb7 opencode]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_idle_status_race_before_transport_is_not_fenced`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_identity_race_before_transport_is_not_fenced[created_ms-48-ordinary]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_identity_race_before_transport_is_not_fenced[created_ms-48-steer]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_identity_race_before_transport_is_not_fenced[pid-302-ordinary]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_identity_race_before_transport_is_not_fenced[pid-302-steer]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_identity_race_before_transport_is_not_fenced[session_id-replacement-ordinary]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_identity_race_before_transport_is_not_fenced[session_id-replacement-steer]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_identity_race_before_transport_is_not_fenced[address-t95-ordinary]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_identity_race_before_transport_is_not_fenced[address-t95-steer]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_identity_race_before_transport_is_not_fenced[turn-5-ordinary]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_identity_race_before_transport_is_not_fenced[turn-5-steer]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_identity_race_before_transport_is_not_fenced[role-sol1-ordinary]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_identity_race_before_transport_is_not_fenced[role-sol1-steer]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_identity_race_before_transport_is_not_fenced[team-other-ordinary]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_identity_race_before_transport_is_not_fenced[team-other-steer]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_identity_race_before_transport_is_not_fenced[kind-claude-ordinary]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_identity_race_before_transport_is_not_fenced[kind-claude-steer]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_identity_race_before_transport_is_not_fenced[name-dev-replaced-ordinary]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_identity_race_before_transport_is_not_fenced[name-dev-replaced-steer]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_busy_transcript_echo_is_not_fresh_exact_sender_proof[foreign-sender]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_busy_transcript_echo_is_not_fresh_exact_sender_proof[spacing-edit]`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_compare_and_submit_are_not_atomic_after_final_read`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_native_queue_hidden_boundary_edit_cannot_be_popped_or_submitted`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_exact_late_provider_proof_does_not_close_uncertain_once`
- `tests/test_q2266_say_submit_gate.py::test_q2266_repro_handoff_wrapped_boundary_edit_cannot_authorize_enter`
