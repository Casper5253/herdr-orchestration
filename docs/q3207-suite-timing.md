# Q-3207 suite timing audit

## Result

**Target missed.** The final matched full-suite pair reduced external monotonic wall time from **139.913028 s** to **114.968766 s**, saving **24.944262 s (17.83%)**. A one-third reduction required at most **93.275352 s**, so the final run missed the target by **21.693414 s**.

This is a **single final before/after pair**, not a median. A repeat baseline run was used as a noise check; repeating both final sides was not practical within the remaining Free budget. The first baseline had been **153.197292 s**, so baseline spread across two runs was **13.284265 s**. Even the most favorable pairing of those measurements would remain below one third, so the miss is not caused only by which baseline is quoted.

## Measurement method

Both sides used the same locked interpreter and environment, serial test order, selection, and flags. Fresh equal-length scratch parents were used for every run. Their concrete machine-local paths and the retained stdout/XML paths are deliberately not published here.

```sh
venv_python=.artifacts/cloud-env/Q-3207/bin/python
"$venv_python" -m pytest tests -q \
  --durations=0 \
  --junitxml=.artifacts/Q-3207/<label>.xml \
  --basetemp=<fresh-equal-length-scratch-parent>
```

The outer runner recorded `time.monotonic()` before and after the pytest subprocess, retained stdout, stderr, JUnit XML, exit status, and the exact local command in `.artifacts/Q-3207`. Platform: Linux 6.8.0-1060-aws, x86_64, glibc 2.35, Python 3.11.18, pytest 9.1.1, iniconfig 2.3.1, packaging 23.2, pluggy 1.7.0, pygments 2.21.0.

Final matched pair:

| side | external wall s | pytest-reported s | summed JUnit node s | exit |
|---|---:|---:|---:|---:|
| before | 139.913028 | 138.44 | 134.747 | 1 |
| after | 114.968766 | 113.34 | 109.187 | 1 |

Both runs collected exactly **4,648 JUnit nodes**: **4,428 passed, 204 skipped, 16 failed**, plus **41 subtests passed** and 95 warnings. The node-id sets were identical, and every node had the same passed/skipped/failed outcome in both runs. The exit status is 1 only because of the 16 pre-existing failures.

## Three test-infrastructure changes

No production files, tests, assertions, selections, skips, timeouts under test, or coverage configuration were changed.

1. **Responsive in-process HTTP server shutdown.** Tests patch `socketserver.BaseServer.serve_forever` so an omitted poll interval is 10 ms rather than the stdlib default 500 ms. Shutdown semantics are unchanged; the server still stops only after `shutdown()` is observed. Measured effect in the matched pair: `test_teamboard_opinions` 10.380 s to 0.512 s, `test_teamboard_spar_integration` 9.165 s to 0.667 s, and `test_teamboard_serve` 2.567 s to 0.106 s. These files do not use the other two mechanisms, so this attribution is direct.
2. **Responsive positive polling with real deadlines.** `say_replay`, `say_composer`, `say_proof`, and `check` use a test clock wrapper that preserves real `monotonic` deadlines but caps each otherwise idle poll at 1 ms. It does not change deadline values or negative waits. Direct examples: the compaction admission node fell from 3.149 s to 0.163 s, and the heavy-lock contention node from 2.043 s to 0.028 s. Intentional negative waits remained intact: the ocrun idle-limit node stayed 2.546 s versus 2.541 s and the three ledger deadline nodes stayed about 1.04-1.11 s.
3. **Isolate incidental background processes.** Ordinary delivery tests no longer spawn detached handoff observer processes; observer behavior remains directly covered by tests that invoke or replace `handoff_check.run`, `observe`, and `observe_cloud_finish`. Git automatic maintenance is disabled through test-process configuration so a background maintenance lock cannot mutate a fixture repository while it is copied. These are isolation changes, not changes to delivery or Git assertions. Full-suite per-change savings are not claimed because this change was not isolated in a separate full run.

## Twenty slowest baseline tests

Times below are JUnit seconds from the final baseline run. The phase split is from pytest durations output; all are call-dominated.

| # | baseline node id | before s | after s | dominant phase |
|---:|---|---:|---:|---|
| 1 | `tests/test_jotarium_audit.py::test_audit_fetches_only_needed_item_details_concurrently_on_a_3000_item_fake_board` | 3.174 | 3.207 | call 3.17 |
| 2 | `tests/test_compaction_admission.py::test_two_concurrent_senders_wait_their_turn` | 3.149 | 0.163 | call 3.15 |
| 3 | `tests/test_runtime.py::test_activate_switches_pointer_and_keeps_the_previous_build` | 2.672 | 2.157 | call 2.66 |
| 4 | `tests/test_ocrun.py::test_working_run_past_idle_limit_finishes_ok` | 2.546 | 2.541 | call 2.54 |
| 5 | `tests/test_check.py::test_a_second_check_waits_while_the_first_holds_the_lock` | 2.043 | 0.028 | call 2.04 |
| 6 | `tests/test_q2144.py::test_rollback_compile_failure_preserves_pointers` | 1.886 | 1.396 | call 1.87 |
| 7 | `tests/test_q2144.py::test_rollback_recompiles_the_previous_build` | 1.819 | 1.683 | call 1.79 |
| 8 | `tests/test_runtime.py::test_activate_refuses_a_state_format_change_unless_allowed` | 1.761 | 1.727 | call 1.74 |
| 9 | `tests/test_q2144.py::test_reactivation_regenerates_caches_after_stale_bytecode_is_purged` | 1.709 | 1.768 | call 1.69 |
| 10 | `tests/test_q2141.py::test_no_direct_rpartition_dash_in_production_or_test_helpers` | 1.485 | 2.574 | call 1.48 |
| 11 | `tests/test_runtime.py::test_rollback_refuses_a_pre_lock_first_build` | 1.413 | 1.400 | call 1.40 |
| 12 | `tests/test_runtime.py::test_both_shims_follow_the_current_build_after_activation_and_rollback` | 1.367 | 1.412 | call 1.35 |
| 13 | `tests/test_q2144.py::test_compile_failure_refuses_activation_and_preserves_pointers` | 1.218 | 1.136 | call 1.20 |
| 14 | `tests/test_runtime.py::test_new_shim_loads_the_activated_commit_not_a_dirty_checkout` | 1.108 | 1.057 | call 1.09 |
| 15 | `tests/test_ledger.py::test_lock_is_not_stolen_while_pid_alive` | 1.112 | 1.114 | call 1.11 |
| 16 | `tests/test_ledger.py::test_recovery_respects_lock_deadline_across_processes` | 1.085 | 1.038 | call 1.08 |
| 17 | `tests/test_muse.py::test_overlapping_first_sends_keep_one_thread` | 1.064 | 1.081 | call 1.06 |
| 18 | `tests/test_teamboard_spar_integration.py::test_unavailable_store_write_failure_and_saved_feedback_never_lie` | 1.040 | 0.036 | call 1.04 |
| 19 | `tests/test_ledger.py::test_k1_dead_owner_lock_recovery_preserves_mutual_exclusion` | 1.038 | 1.043 | call 1.04 |
| 20 | `tests/test_teamboard_spar_integration.py::test_registered_spar_save_requires_current_source[unreadable]` | 1.022 | 0.033 | call 1.02 |

Measured causes:

- The jotarium test intentionally injects 50 ms fake-board latency; it is not an infrastructure accident.
- The compaction and check tests were positive polls: one used a 3 s retry poll and one a 2 s heavy-lock poll.
- Runtime and Q-2144 tests repeatedly export a commit, run a self-check subprocess, and serially byte-compile an install or rollback.
- The ocrun and ledger tests intentionally prove idle, lock-death, and recovery deadlines; reducing those waits would change behavior under test.
- The Q-2141 guard serially parses and walks 223 Python files.
- Teamboard tests each create and shut down in-process HTTP servers; shutdown waited for the default 500 ms `serve_forever` poll.
- The muse overlapping-send node includes a one-second negative synchronization wait and was deliberately left unchanged.

## Pre-existing failures

The same 16 failures were present before and after:

- `tests/test_runtime.py::test_new_shim_loads_the_activated_commit_not_a_dirty_checkout`
- `tests/test_runtime.py::test_both_shims_follow_the_current_build_after_activation_and_rollback`
- `tests/test_install.py::test_fresh_home_installs_the_binding_entry`
- `tests/test_install.py::test_existing_entries_are_kept_and_ours_appended_once`
- `tests/test_install.py::test_rerun_is_a_noop_for_hooks_json`
- `tests/test_install.py::test_unparseable_hooks_json_is_refused_untouched`
- `tests/test_install.py::test_dry_run_prints_and_changes_nothing`
- `tests/test_install.py::test_a_linked_worktree_never_installs_into_the_real_home[True]`
- `tests/test_install.py::test_a_linked_worktree_never_installs_into_the_real_home[False]`
- `tests/test_teamboard_collect.py::AgentRowsAndPlainHistory::test_agents_first_rows_working_idle_offline_and_details`
- `tests/test_teamboard_collect.py::Q1884RowFixtures::test_recent_open_ledger_task_cannot_establish_current_lead_work`
- `tests/test_q3061_builder_root_preflight.py::test_missing_or_invalid_builder_cwd_fails_closed_before_effects[malformed-cwd]`
- `tests/test_test_quality.py::test_js_no_assertion_is_flagged`
- `tests/test_test_quality.py::test_js_truthiness_is_flagged`
- `tests/test_test_quality.py::test_js_mocking_the_subject_is_flagged`
- `tests/test_test_quality.py::test_ts_fixture_covers_each_rule`

## Rejected optimizations and limitations

- Parallel bytecode compilation was measured as a diagnostic but rejected because the brief explicitly disallows parallelizing.
- Suppressing `fsync` was measured as a diagnostic and rejected. It reduced wall time substantially but introduced checkpoint/step failures: checkpoint validation depends on file-time ordering after ledger updates, so removing real write synchronization changed outcomes.
- Extending fast polling to context/ocrun loops was rejected because unresolved waits became CPU-bound and slowed the suite.
- No compliant optimization was found for intentional idle/deadline waits, repeated runtime export/compile work, cold Python subprocess startup in hook tests, serial AST parsing, or durability-preserving atomic writes.
- Consequently the one-third target was not met. The reported result is a truthful miss rather than a target met by filtering, skipping, parallelism, weaker durability, or altered assertions.
