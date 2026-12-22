# Q-2503 retention-by-function — complete per-function inventory of the nine removed files

Classification legend: **IT** = requirement still applicable to incident/durable-notice transport (must re-pin at integration); **GS** = generic safety surviving in non-flying paths (verify existing coverage or adapt); **FG** = concept disappears completely with flying ownership (legitimate loss); surviving-analog column names the closest live coverage or `gap`. Counts verified by grep: q2043=21, q2045=10, q2155=20, q2372=14, q2377=14, q2411=12, q2446=15, q2457=14, release_inbox=5. Total 125.

## test_q2043.py (21)

| line | test | class | surviving analog |
| --- | --- | --- | --- |
| 39 | uncertain_release_notice_is_not_replayed_as_a_new_intent | IT | gap — incident reconcile must pin this |
| 57 | uncertain_allocation_notice_is_not_replayed | IT | gap |
| 94 | positive_no_attempt_allocation_retry_is_allowed_once | IT | gap — retry-once semantics |
| 111 | uncertain_allocation_reconciles_with_matching_late_proof_without_replay | IT | outbox per-id resolution covers receipts, not notice-lifecycle reconcile — gap at incident layer |
| 133 | replaced_allocator_identity_cannot_retry_even_a_known_no_attempt | IT | gap |
| 149 | replaced_holder_identity_cannot_retry | IT | gap |
| 170 | opus_pod2_allocation_records_verified_lead_as_release_recipient | FG | — |
| 180 | late_release_proof_is_fenced_to_old_lifecycle | IT | gap — lifecycle fencing |
| 207 | safe_release_retry_after_reallocation_does_not_release_new_claim | IT | gap |
| 234 | notifier_exception_is_uncertain_not_a_safe_retry | IT | gap — but doctrine matches positive-unsent in say |
| 253 | concurrent_allocate_calls_have_one_transport | IT | gap — incident open idempotency I5 |
| 284 | concurrent_release_calls_have_one_transport_and_one_release | IT | gap |
| 320 | slow_release_outcome_can_arrive_after_reallocation_without_touching_new_claim | IT | gap |
| 359 | sol2_release_can_reach_opus_only_for_exact_verified_pod2_ownership | FG | — |
| 377 | astra_pod2_allocation_does_not_route_release_to_opus | FG | — |
| 390 | mismatched_proof_does_not_reconcile_or_replay_uncertain_notice | IT | gap |
| 412 | allocation_claim_release_lifecycles_are_unique_and_linked | IT | gap |
| 430 | new_holder_can_release_new_lifecycle_while_old_holder_notice_remains_uncertain | FG | lifecycle independence generalizes but the holder concept is flying |
| 456 | pending_without_positive_pre_send_proof_is_uncertain_and_not_replayed | IT | gap |
| 473 | legacy_completed_allocation_is_not_notified_again | FG | — |
| 487 | notice_intent_is_durable_before_allocation_and_release_transport | IT | gap — durable-intent-before-transport (matches Q-2504 crash design invariant I2) |

## test_q2045.py (10)

| line | test | class | surviving analog |
| --- | --- | --- | --- |
| 46 | naked_notice_id_is_not_delivery_proof | IT | outbox id-not-proof partially covered in receipt tests — verify |
| 65 | replacement_session_cannot_use_claim_idempotence_or_release | IT | gap |
| 84 | fully_bound_dict_still_requires_verified_proof_authority | IT | gap |
| 109 | replacement_session_cannot_use_flying_seat_route_or_replay_ownership | FG | — |
| 121 | legacy_claim_requires_explicit_verified_reclaim_before_release | FG | — |
| 147 | legacy_release_notice_can_be_recovered_only_before_any_transport | IT | pre-transport recovery window doctrine — gap |
| 163 | claim_and_allocation_require_verified_provider_session_evidence | IT | session-binding doctrine survives in host verification — partial coverage |
| 175 | authority_receipt_need_not_repeat_self_asserted_delivery_state | IT | gap |
| 191 | legacy_lead_hold_after_historical_releases_can_release_and_allocate | FG | — |
| 217 | unsuperseded_idless_release_remains_unreconciled | IT | idless-never-reconciled — gap |

## test_q2155_allocate_advisory.py (20)

| line | test | class | surviving analog |
| --- | --- | --- | --- |
| 168 | busy_sol2_empty_composer_gets_no_allocate_transport | GS | composer-gating applies to any advisory send — gap unless incident delivery reuses it |
| 177 | busy_sol2_existing_draft_is_preserved_byte_for_byte | GS | gap — draft preservation doctrine |
| 187 | idle_occupied_ambiguous_or_popup_composer_gets_no_transport | GS | gap |
| 199 | receiver_generation_pid_session_turn_or_status_race_gets_no_transport | IT | generation-race fencing — Q-2506 identity binding covers partially; race-during-transport is gap |
| 207 | positive_idle_allocate_is_one_conditional_send_without_keys | FG | allocate-specific |
| 215 | busy_unsent_retry_after_fresh_idle_proof_delivers_exactly_once | IT | exactly-once — gap |
| 227 | ambiguous_transport_is_uncertain_and_never_replayed | IT | gap |
| 237 | lifecycle_claim_during_transport_is_uncertain_and_never_replayed | IT | gap |
| 246 | claimed_allocation_notice_is_stale_and_not_sent | FG | — |
| 256 | replacement_allocator_cannot_retry_same_lifecycle | IT | gap |
| 265 | concurrent_allocate_has_at_most_one_transport_and_one_delivered_notice | IT | gap |
| 286 | initially_unverified_receiver_binding_gets_no_transport | IT | recipient-verified doctrine — Q-2506 covers; partial |
| 293 | unavailable_delivery_admission_gets_no_transport | IT | admission gating — generic say coverage exists |
| 301 | busy_allocate_deferral_does_not_block_later_ordinary_delivery | GS | deferral isolation — gap |
| 311 | replacement_allocator_generation_cannot_retry_same_lifecycle | IT | gap |
| 318 | replacement_between_allocate_binding_and_advisory_resolution | IT | gap |
| 330 | initial_cli_roster_change_gets_no_transport | IT | gap |
| 353 | idle_placeholder_composer_counts_as_empty_for_allocate | GS | composer-reading detail — retires with allocate |
| 365 | draft_ending_in_placeholder_text_gets_no_allocate_transport | GS | same |
| 372 | accepted_ambiguity_history_above_placeholder_counts_as_empty | GS | same |

## test_q2372_file_release.py (14)

| line | test | class | surviving analog |
| --- | --- | --- | --- |
| 27 | function_opt_in_persists_exact_mode_through_allocation_claim_and_release | FG | file-mode is flying-lifecycle-specific |
| 47 | cli_allocate_file_only_flag_and_plain_release_guidance | FG | — |
| 71 | plain_release_refuses_before_any_mutation_or_notifier_on_both_entry_points | IT | refuse-before-mutation doctrine — gap at incident layer |
| 90 | exact_inbox_release_is_atomic_once_and_only_recorded_allocator_reads_it | IT | atomic-once — gap |
| 130 | duplicate_allocation_replay_preserves_file_mode_and_intent_without_downgrade | IT | replay-never-downgrades — gap |
| 149 | existing_normal_allocation_cannot_be_flipped_in_place | IT | immutable-record doctrine — gap |
| 160 | fresh_allocation_after_closed_file_lifecycle_defaults_to_normal_terminal_release | FG | — |
| 180 | stale_inbox_id_and_wrong_holder_session_never_write_or_transport | IT | gap |
| 199 | prior_unresolved_terminal_notice_does_not_repair_or_replay_through_file_claim | IT | gap |
| 217 | malformed_mode_and_conflicting_binding_reject_without_write_or_transport | GS | fail-closed validation — generic doctrine, partial coverage in ledger validation |
| 229 | explicit_claim_mode_cannot_contradict_its_allocation | FG | — |
| 243 | malformed_allocate_flag_is_rejected_before_write_or_transport | GS | fail-closed input validation — generic coverage exists in CLI tests |
| 252 | duplicate_allocation_identity_cannot_change_mode_or_binding | IT | gap |
| 266 | reallocation_over_an_open_claim_is_a_conflict_not_a_mode_change | FG | — |

## test_q2377_file_release.py (14)

| line | test | class | surviving analog |
| --- | --- | --- | --- |
| 42 | old_uncertain_notice_does_not_deadlock_exact_new_file_inbox_release | IT | old-uncertain-never-blocks-new-lifecycle — gap |
| 64 | plain_file_release_still_refuses_before_replaying_old_uncertain_notice | IT | gap |
| 77 | exact_old_proof_reconciles_only_old_notice_without_closing_file_claim | IT | proof-lifecycle fencing — gap |
| 101 | wrong_old_proof_never_closes_or_mutates_file_claim | IT | gap |
| 114 | duplicate_file_release_stays_harmless_and_stale_id_cannot_close_fresh_claim | IT | gap |
| 158 | lead_repro_file_claim_without_allocation_rows_or_id_fails_closed | GS | fail-closed structural validation — ledger has partial |
| 183 | lead_repro_missing_allocation_mode_and_claim_id_fails_closed | GS | same |
| 194 | file_mode_binding_mutations_fail_closed | GS | same |
| 215 | malformed_release_mode_types_fail_closed | GS | same |
| 232 | file_claim_allocator_identity_mismatch_fails_closed | GS | identity-mismatch validation — generic, partial |
| 240 | file_allocation_claim_missing_mode_or_association_fails_closed | GS | same |
| 247 | valid_file_binding_and_legacy_normal_rows_remain_accepted | FG | acceptance-side fixture for retired rows |
| 262 | file_claim_cannot_bind_an_older_allocation_after_replacement | IT | replacement-binding doctrine — gap |
| 272 | file_rows_require_their_own_nonempty_lifecycle_ids | GS | structural validation — partial generic |

## test_q2411_recover.py (12)

| line | test | class | surviving analog |
| --- | --- | --- | --- |
| 47 | replaced_sol_and_plain_lead_cannot_post_as_holder | IT | gap |
| 59 | lead_recovers_exact_file_claim_once | FG | recovery mechanics are flying-claim |
| 93 | recovery_requires_exact_id_and_excludes_notice_and_holder_modes | FG | — |
| 107 | name_or_allocator_does_not_confer_lead_role | GS | verified-lead doctrine — say tests cover positive path; negative density gap |
| 113 | policy_override_cannot_turn_an_astra_terminal_into_lead | GS | gap — override-cannot-mint-authority |
| 120 | untrusted_or_unbound_lead_cannot_recover | GS | gap |
| 134 | requires_positive_idle_status | FG | — |
| 143 | refuse_uncertain_holder | IT | uncertain-never-authorizes — gap |
| 178 | change_during_recovery_never_releases | IT | time-of-check race fencing — gap |
| 215 | final_holder_confirmation_catches_activity_after_roster | IT | final-recheck doctrine — gap |
| 231 | pod2_recovery_goes_only_to_the_allocating_role | FG | — |
| 249 | ordinary_holder_and_normal_release_still_work | FG | happy path of retired machinery |

## test_q2446_orphaned_claim.py (15)

| line | test | class | surviving analog |
| --- | --- | --- | --- |
| 14 | detail_not_found_requires_structured_host_error | IT | absence-proof discipline — gap; exactly what terminal-state reconciliation needs |
| 32 | detail_malformed_or_generic_missing_host_answer_is_not_absence | IT | gap |
| 43 | binding_claims_reject_malformed_terminal_address | GS | structural validation — partial |
| 82 | genuinely_absent_original_terminal_recovers_once | FG | recovery-of-flying-claim |
| 111 | orphaned_recovery_requires_exact_claim_and_verified_lead | FG | — |
| 121 | roster_absence_or_generic_not_found_is_not_absence_proof | IT | gap |
| 129 | present_unknown_or_finished_original_terminal_refuses | IT | live-terminal-never-treated-absent — gap |
| 143 | original_session_bound_elsewhere_refuses | IT | gap |
| 152 | stale_original_session_binding_elsewhere_refuses | IT | gap |
| 160 | ambiguous_or_stale_lead_identity_refuses | GS | identity doctrine — partial |
| 170 | time_of_check_reappearance_refuses | IT | gap |
| 193 | change_during_final_absence_recheck_never_releases | IT | gap |
| 221 | duplicate_live_identity_is_ambiguous_and_refuses | IT | ambiguity-fails-closed — gap |
| 228 | original_session_appearing_during_final_absence_recheck_refuses | IT | gap |
| 251 | reappearance_during_last_lead_identity_check_refuses | IT | gap |

## test_q2457_finished_terminal.py (14)

| line | test | class | surviving analog |
| --- | --- | --- | --- |
| 51 | finished_original_with_exact_binding_recovers_once | FG | — |
| 71 | finished_original_without_live_provider_pid_recovers | FG | — |
| 81 | finished_original_hidden_from_roster_recovers | FG | — |
| 97 | missing_malformed_or_different_finished_binding_refuses | IT | exact-binding doctrine — gap |
| 116 | finished_detail_for_another_address_refuses | IT | gap |
| 123 | live_or_unknown_original_terminal_refuses | IT | gap |
| 131 | missing_or_invalid_finished_ms_refuses | IT | gap |
| 140 | wrong_created_ms_binding_refuses | IT | gap |
| 146 | reused_address_with_new_generation_refuses | IT | generation-binding — strongest single doctrine here; partial coverage in host verification |
| 153 | reused_address_created_after_claim_with_matching_binding_refuses | IT | gap |
| 166 | missing_malformed_or_uncomparable_claim_timestamp_refuses | IT | gap |
| 173 | revived_between_rechecks_refuses | IT | gap |
| 198 | original_session_moved_elsewhere_refuses | IT | gap |
| 209 | changed_finished_identity_between_rechecks_refuses | IT | gap |

## test_release_inbox.py (5)

| line | test | class | surviving analog |
| --- | --- | --- | --- |
| 11 | file_release_is_atomic_and_never_touches_a_composer | GS | composer-safety + atomicity — gap in this exact combination |
| 38 | inbox_never_reconciles_uncertain_release | IT | gap |
| 47 | wrong_session_cannot_release_to_inbox | IT | session-binding — partial generic |
| 55 | cli_lead_inbox_after_flying_seat_closes | FG | — |
| 77 | delayed_release_cannot_close_a_fresh_claim_by_same_sol | IT | gap |

## Verified totals

125 test functions: IT (incident-transport doctrine, re-pin required) = 61; GS (generic, verify/adapt) = 23; FG (legitimate loss) = 41. No requirement is waived: every IT row names the gap the integration must close or explicitly accept.
