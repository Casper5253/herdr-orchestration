# Q-2143 Linux full-suite triage

Exact unchanged-base command:

```sh
cd /home/ubuntu/repos/herdr-q2143-base  # clean exact-base checkout
/usr/bin/time -f 'WALL_SECONDS=%e' -o .artifacts/q2143-baseline/time.txt \
  /home/ubuntu/repos/herdr-q2143/.artifacts/cloud-env/Q-2143/bin/python -m pytest \
  --junitxml=.artifacts/q2143-baseline/junit.xml \
  > .artifacts/q2143-baseline/pytest.stdout.log \
  2> .artifacts/q2143-baseline/pytest.stderr.log
```

Those exact-base artifacts were copied verbatim to `.artifacts/q2143-baseline-rerun/`
in this task checkout for review. `pytest.stderr.log` is zero bytes.

First observed at `f15a2fb714ccac5440b9481e05166fa308e58c81`: exit 1, 2,976
passed, 41 failed, 134 skipped, 3,151 collected/testcases, 149.57 seconds. An
independent exact-base rerun with separate stdout/stderr observed exit 1, 2,975
passed, 42 failed, 134 skipped, 161.50 seconds; its only additional identity was
the intermittent checkpoint timestamp failure below. The union is therefore 42
unique baseline failure identities, not a blind count increment. The two
reported NameErrors were independently confirmed as exactly
`tests/test_host_tools.py::test_a_failed_read_raises` and
`tests/test_host_tools.py::test_a_malformed_read_response_raises`; the other 39
first-run failure identities were the non-NameError residue. Raw separated
stdout/stderr and JUnit XML are retained under `.artifacts/q2143-baseline-rerun/`;
the first combined capture and XML remain under `.artifacts/q2143-baseline/`.

| Exact identity | Root cause and evidence | Class | Disposition |
| --- | --- | --- | --- |
| `tests/test_balance.py::test_process_scan_recognizes_the_pinned_shim_ocrun_shape` | `ps` output could be width-truncated before the trailing `ocrun` token; direct scan stayed 0 | production/Linux | fixed with unlimited-width `ps -ww` |
| `tests/test_balance.py::test_process_scan_pattern_and_json_shape` | test asserted the Windows PowerShell probe while Linux correctly used `sh`/`ps` | fixture/platform | fixed by explicit platform assertion |
| `tests/test_host_identity.py::test_own_accepts_the_msys_exec_shim_shape` | hard `os.name` gate rejected even an injected MSYS proof map | production portability | fixed; real Linux map remains empty/fail-closed |
| `tests/test_host_identity.py::test_hc_binding_counts_a_provider_reached_only_through_the_overlay` | same hard `os.name` gate | production portability | fixed |
| `tests/test_host_identity.py::test_all_members_reads_the_msys_map_once_for_the_whole_listing` | same hard `os.name` gate | production portability | fixed |
| `tests/test_host_tools.py::test_run_uses_the_resolved_executable` | `pathlib.Path` does not parse Windows backslash paths on Linux | fixture/platform | fixed with Windows-path-aware assertion |
| `tests/test_host_tools.py::test_a_failed_read_raises` | production `NameError: name` in `read_address` error path | production | fixed to name the terminal |
| `tests/test_host_tools.py::test_a_malformed_read_response_raises` | same production `NameError` | production | fixed |
| `tests/test_cli.py::test_checkpoint_includes_committed_changes_for_owned_files` | intermittent precision loss: a checkpoint written hundreds of nanoseconds after the ledger update could compare equal after float/datetime microsecond conversion | production timing | fixed with nanosecond-order validation plus a deterministic sub-microsecond regression test |
| `tests/test_install.py::test_fresh_home_installs_the_binding_entry` | integration invokes `C:\Windows\...\powershell.exe`, absent on Linux | platform | remains exact expected failure; Windows follow-up |
| `tests/test_install.py::test_existing_entries_are_kept_and_ours_appended_once` | same missing Windows PowerShell prerequisite | platform | remains exact expected failure; Windows follow-up |
| `tests/test_install.py::test_rerun_is_a_noop_for_hooks_json` | same missing Windows PowerShell prerequisite | platform | remains exact expected failure; Windows follow-up |
| `tests/test_install.py::test_unparseable_hooks_json_is_refused_untouched` | same missing Windows PowerShell prerequisite | platform | remains exact expected failure; Windows follow-up |
| `tests/test_install.py::test_dry_run_prints_and_changes_nothing` | same missing Windows PowerShell prerequisite | platform | remains exact expected failure; Windows follow-up |
| `tests/test_ledger.py::test_case_folded_paths` | Linux is case-sensitive, while the contract under test is Windows path folding | fixture/platform | fixed by simulating folded `normcase` explicitly |
| `tests/test_muse.py::test_status_names_the_removal_command_for_a_legacy_logon_task` | parser test injected a runner but production returned empty before using it off Windows | production test seam | fixed; real non-Windows default still returns empty without invoking anything |
| `tests/test_muse.py::test_watch_restart_reuses_confirmed_outbox_after_journal_interruption` | fixture monkeypatch had stale two-argument `resolve` signature | fixture | fixed signature, transport/assertions unchanged |
| `tests/test_opencode_go.py::test_api_failure_preserves_local_estimate` | SQLite 3.37.2 in locked Python cannot parse the `->` JSON operator | production portability | fixed through `json_extract` plus typed conversion |
| `tests/test_opencode_overlay.py::test_overlay_matches_the_one_off_permission_model` | test compared Linux concrete-home rendering directly with portable `$HOME` Windows overlay keys | fixture/platform | fixed by normalizing the rendered home prefix in the comparator |
| `tests/test_q2100.py::test_actual_dispatch_still_validates_recipient_scope` | POSIX absolute brief paths were not recognized as write-scope roots | production portability | fixed absolute-token recognition |
| `tests/test_q2100.py::test_actual_dispatch_retry_still_validates_report_owner` | early obsolete/brief protection returned `uncertain` before deterministic report-owner validation | production ordering | fixed by validating report owner before obsolete replay handling |
| `tests/test_q2100.py::test_new_brief_bare_retry_still_validates_report_owner` | same ordering root cause | production ordering | fixed |
| `tests/test_runtime.py::test_new_shim_loads_the_activated_commit_not_a_dirty_checkout` | integration invokes missing Windows PowerShell | platform | remains exact expected failure; Windows follow-up |
| `tests/test_runtime.py::test_both_shims_follow_the_current_build_after_activation_and_rollback` | same missing Windows PowerShell prerequisite | platform | remains exact expected failure; Windows follow-up |
| `tests/test_say_receipts.py::test_the_same_cross_repo_brief_passes_when_the_pane_is_in_the_named_worktree` | POSIX absolute `Work in ...` path was ignored, so validation fell back to the brief repo root | production portability | fixed absolute-token recognition |
| `tests/test_test_quality.py::test_js_no_assertion_is_flagged` | JS analyzer needs `node`; exact locked Python-only Linux environment has no node and scope forbids installing it | environment | remains exact expected failure; separate environment/runtime follow-up |
| `tests/test_test_quality.py::test_js_truthiness_is_flagged` | same missing node prerequisite | environment | remains exact expected failure |
| `tests/test_test_quality.py::test_js_mocking_the_subject_is_flagged` | same missing node prerequisite | environment | remains exact expected failure |
| `tests/test_test_quality.py::test_ts_fixture_covers_each_rule` | same missing node prerequisite | environment | remains exact expected failure |
| `tests/test_usage.py::test_opencode_usage[False]` | SQLite 3.37.2 rejected `->` with `near ">": syntax error` | production portability | fixed |
| `tests/test_usage.py::test_opencode_usage[True]` | same SQLite operator incompatibility | production portability | fixed |
| `tests/test_usage.py::test_opencode_usage_keeps_same_timestamp_errors_in_insertion_order` | same SQLite operator incompatibility | production portability | fixed |
| `tests/test_usage.py::test_shared_pool_dashboard_calibration_includes_models_outside_ladders` | same SQLite operator incompatibility | production portability | fixed |
| `tests/test_usage.py::test_empty_database_is_a_fresh_available_pool` | same SQLite operator incompatibility | production portability | fixed |
| `tests/test_usage.py::test_legacy_documentation_table_does_not_supply_missing_pool_caps` | database error pre-empted the intended missing-cap error | production portability | fixed |
| `tests/test_usage.py::test_usage_snapshot` | same SQLite operator incompatibility | production portability | fixed |
| `tests/test_usage.py::test_cli_usage_prints_json` | same SQLite operator incompatibility | production portability | fixed |
| `tests/test_usage.py::test_opencode_usage_dashboard_reading` | same SQLite operator incompatibility | production portability | fixed |
| `tests/test_usage.py::test_opencode_usage_monthly_window_is_calendar_month` | same SQLite operator incompatibility | production portability | fixed |
| `tests/test_usage.py::test_opencode_usage_ignores_stale_dashboard_reading` | same SQLite operator incompatibility | production portability | fixed |
| `tests/test_usage.py::test_opencode_usage_dashboard_reading_expires` | same SQLite operator incompatibility | production portability | fixed |
| `tests/test_worktree.py::test_remove_reports_junction_restore_failure_when_unregister_fails` | test injected failure into the Windows junction helper, while Linux correctly restores through `os.symlink` | fixture/platform | fixed to inject the platform-active restore primitive |

The 134 skips are exact pre-existing platform/prerequisite skips and are enumerated
individually in `tests/linux-failure-baseline.json`; none is broadened or hidden.
The remaining 11 failures are also exact entries there. The gate rejects any new
identity even when total failure count is unchanged or lower.
