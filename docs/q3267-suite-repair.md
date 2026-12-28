# Q-3267 suite repair

Merged base: `6073ca8d1ca5fdcd1733533af7cc303f1d09c2cd`.
Locked environment: Python 3.11.18, `requirements-test.txt` SHA256 `6f6d8c1be1458954ab89199955644ccd810ec5c4e1dd107e69a90626598fde3b`.

## Decision table for the 23 named failures

The product rule stays strict: a delivery may use composer evidence only when the screen positively says `complete is True`. Real `HcHost` reads carry that metadata. Plain strings in these fakes represented complete synthetic panes, so the fakes were incomplete test doubles rather than evidence of a product regression.

| Case | Decision | Repair |
| --- | --- | --- |
| `tests/test_q2100.py::test_lead_mention_of_opencode_brief_path_is_not_a_brief_dispatch` | fake missing complete-screen metadata | use shared `screen_text` |
| `tests/test_q2100.py::test_quoted_mention_is_not_a_dispatch` | fake missing complete-screen metadata | use shared `screen_text` |
| `tests/test_q2100.py::test_mention_retry_is_not_validated_as_a_brief` | fake missing complete-screen metadata | use shared `screen_text` |
| `tests/test_q2013.py::test_normal_send_enforces_ownership_even_with_force_and_control` | fake missing complete-screen metadata | use shared `screen_text` |
| `tests/test_q2013.py::test_correct_worker_report_owner_passes_brief_validation` | fake missing complete-screen metadata | use shared `screen_text` |
| `tests/test_q2014.py::test_interactive_own_sol_report_owner_passes` | fake missing complete-screen metadata | use shared `screen_text` |
| `tests/test_q3061_builder_root_preflight.py::test_fresh_matching_builder_root_passes_through_the_normal_caller` | fake missing complete-screen metadata | use shared `screen_text` |
| `tests/test_q3061_builder_root_preflight.py::test_nested_write_roots_reduce_to_their_single_task_root` | fake missing complete-screen metadata | use shared `screen_text` |
| `tests/test_q3061_builder_root_preflight.py::test_missing_or_invalid_builder_cwd_fails_closed_before_effects[malformed-cwd]` | metadata fault masked a platform-dependent test fault | use shared `screen_text`; make the malformed path absolute from the current platform anchor |
| `tests/test_q3061_builder_root_preflight.py::test_link_alias_of_the_same_root_passes` | fake missing complete-screen metadata | use shared `screen_text` |
| `tests/test_key_stream_exclusion.py::test_delivery_without_timestamp_must_not_block_forever` | fake missing complete-screen metadata | use shared `screen_text` |
| `tests/test_key_stream_exclusion.py::test_pending_force_reuses_exact_held_reset_record` | fake missing complete-screen metadata | use shared `screen_text` |
| `tests/test_q3140_stale_work.py::test_unacknowledged_delivery_never_drops_distinct_text` | fake missing complete-screen metadata | use shared `screen_text` |
| `tests/test_q3140_stale_work.py::test_changed_brief_content_never_drops` | fake missing complete-screen metadata | use shared `screen_text` |
| `tests/test_q3140_stale_work.py::test_unrelated_seat_session_or_task_never_drops[session_id-ses-other-session]` | fake missing complete-screen metadata | use shared `screen_text` |
| `tests/test_q3140_stale_work.py::test_unrelated_seat_session_or_task_never_drops[task_id-Q-9999]` | fake missing complete-screen metadata | use shared `screen_text` |
| `tests/test_q3140_stale_work.py::test_unrelated_seat_session_or_task_never_drops[target-dev-lead]` | fake missing complete-screen metadata | use shared `screen_text` |
| `tests/test_q3140_stale_work.py::test_cancelled_replacement_is_no_evidence` | fake missing complete-screen metadata | use shared `screen_text` |
| `tests/test_q3140_stale_work.py::test_delayed_report_is_never_replacement_evidence` | fake missing complete-screen metadata | use shared `screen_text` |
| `tests/test_q3140_stale_work.py::test_same_timestamp_is_not_strictly_newer` | fake missing complete-screen metadata | use shared `screen_text` |
| `tests/test_q3140_stale_work.py::test_valid_queued_control_still_delivers` | fake missing complete-screen metadata | use shared `screen_text` |
| `tests/test_q3140_stale_work.py::test_drain_queued_delivers_valid_queued_work_without_acknowledged_replacement` | test fault: drain path lacked the frozen clock used by the other Q-3140 tests, so the fixed synthetic brief date aged out in real time | share the frozen clock in the drain fixture |
| `tests/test_host_contract.py::test_say_sends_through_the_declared_checked_send` | fake missing complete-screen metadata | use shared `screen_text` |

## Additional strict-completeness suite repairs

After the named files went green, the serial full suite exposed the same plain-string fake defect in additional delivery/admission fakes. These were the same regression class and were repaired with the same shared helper, with explicit incomplete test doubles preserved:

| File | Failed cases in the first full run | Decision |
| --- | ---: | --- |
| `tests/test_q2011.py` | 15 | fake missing complete-screen metadata |
| `tests/test_q2047.py` | 9 | fake missing complete-screen metadata |
| `tests/test_q2010_handoff.py` | 8 | fake missing complete-screen metadata; custom incomplete screens preserved |
| `tests/test_q2017.py` | 7 | fake missing complete-screen metadata; explicit `complete=False` control preserved |
| `tests/test_q346_recheck2.py` | 7 | fake missing complete-screen metadata |
| `tests/test_compaction_recheck.py` | 2 | fake missing complete-screen metadata |
| `tests/test_q2510_devin_rules.py` | 1 | fake missing complete-screen metadata |

`tests/test_say_cloud_policy.py` already had a local implementation of the same wrapper; it now uses the one shared helper instead of a copy.

## Results

- Initial named-file red baseline on `6073ca8d1ca5fdcd1733533af7cc303f1d09c2cd`: **23 failed, 99 passed, 3 skipped**.
- Final named seven files, serial: **122 passed, 3 skipped**.
- Additional affected strictness files, serial: **179 passed**.
- Full suite serial with `.artifacts/cloud-env/Q-3267/bin/python -m pytest tests -q -p no:cacheprovider --basetemp=/home/ubuntu/q3267full2`: **15 failed, 4713 passed, 204 skipped, 95 warnings, 41 subtests passed** in 119.01 s.

The remaining 15 are outside the strict-completeness regression set and were not changed because the brief forbids unrelated behavior changes:

| Residual case group | Count | Classification |
| --- | ---: | --- |
| `tests/test_runtime.py` shim activation tests | 2 | Windows PowerShell integration prerequisite is unavailable on this Linux cloud VM; these exact two are already in the reviewed Linux failure baseline |
| `tests/test_install.py` installer integration tests | 7 | Windows PowerShell installer prerequisite is unavailable; five exact cases are in the reviewed baseline and the two linked-worktree cases have the same prerequisite |
| `tests/test_teamboard_collect.py` Windows-path project-name cases | 2 | pre-existing Windows path semantics on a Linux runner; fixing them would be unrelated production behavior change |
| `tests/test_test_quality.py` JavaScript/TypeScript analyzer cases | 4 | node is unavailable in the exact locked Python-only environment; these exact four are already in the reviewed Linux failure baseline |
