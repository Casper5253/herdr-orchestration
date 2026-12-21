import copy
import datetime as dt

from tools.handoff_snapshot import build_snapshot
from tools.handoff_status import evaluate_snapshot

CLOCK = "2026-12-21T10:00:00+00:00"
CAPTURED = "2026-12-21T09:59:50+00:00"
ASSIGNED = "2026-12-21T09:50:00+00:00"
REPORTED = "2026-12-21T09:59:30+00:00"


def terminal(name="dev-cloud1", address="pane-1", *, status="idle", turn=7, created_ms=1000):
    return {"name": name, "address": address, "status": status, "turn": turn, "created_ms": created_ms}


def assignment(worker="dev-cloud1", owner="dev-sol1", *, task="Q-100", assignment_id="a-100", generation=2,
               state="completed", turn=7, created_ms=1000, address="pane-1", claimed=None):
    row = {
        "task_id": task,
        "worker": worker,
        "owner": owner,
        "lead": "dev-astra",
        "assignment_id": assignment_id,
        "generation": generation,
        "state": state,
        "assigned_at": ASSIGNED,
        "captured_at": CAPTURED,
        "terminal_name": worker if worker.startswith("dev-") else "dev-cloud1",
        "terminal_address": address,
        "terminal_created_ms": created_ms,
        "terminal_turn": turn,
    }
    if claimed is not None:
        row["claimed"] = claimed
    return row


def completion(worker="dev-cloud1", owner="dev-sol1", *, task="Q-100", assignment_id="a-100", generation=2,
               state="confirmed", turn=7, created_ms=1000, address="pane-1", reported_at=REPORTED):
    return {
        "task_id": task,
        "worker": worker,
        "owner": owner,
        "assignment_id": assignment_id,
        "generation": generation,
        "state": state,
        "turn": turn,
        "reported_at": reported_at,
        "captured_at": CAPTURED,
        "terminal_name": worker if worker.startswith("dev-") else "dev-cloud1",
        "terminal_address": address,
        "terminal_created_ms": created_ms,
        "terminal_turn": turn,
    }


def source(roster=None, assignments=None, completions=None, captured_at=CAPTURED):
    return {
        "captured_at": captured_at,
        "roster": roster if roster is not None else [terminal()],
        "assignments": assignments if assignments is not None else [assignment()],
        "completions": completions if completions is not None else [completion()],
    }


def build(src, clock=CLOCK, freshness=600):
    return build_snapshot(src, clock=clock, freshness_seconds=freshness)


def codes(result):
    return [row["code"] for row in result["rejections"]]


def evaluate(result):
    return evaluate_snapshot({key: result[key] for key in ("snapshot_time", "terminals", "assignments")}, stale_seconds=600)


def test_good_completion_adapters_to_exactly_one_genuine_handoff():
    result = build(source())
    assert result["rejections"] == []
    assert evaluate(result) == [
        "HANDOFF worker=dev-cloud1 owner=dev-sol1 lead=dev-astra completed=Q-100 "
        "action=assign next approved queued work or ask owner to select next unit"
    ]
    assert result["assignments"][0]["completion"]["state"] == "confirmed"


def test_output_is_checker_compatible_directly_and_deterministic():
    first = build(source())
    second = build(source())
    assert first == second
    assert evaluate_snapshot(first, stale_seconds=600) == evaluate(first)
    assert set(first) == {"snapshot_time", "terminals", "assignments", "rejections"}
    assert set(first["terminals"][0]) == {"name", "address", "status", "turn"}
    assert set(first["assignments"][0]) == {
        "task_id", "worker", "owner", "lead", "assignment_id", "generation", "state",
        "completion", "successor", "parked",
    } | ({"claimed"} if "claimed" in first["assignments"][0] else set())


def test_idle_turn_without_explicit_success_is_not_completion():
    result = build(source(completions=[]))
    assert codes(result) == ["missing-completion-evidence"]
    lines = evaluate(result)
    assert lines[0].startswith("UNKNOWN worker=dev-cloud1")
    assert "missing-completion-evidence" in lines[0]
    assert not any(line.startswith("HANDOFF") for line in lines)


def test_report_path_only_is_not_completion_and_never_leaks():
    comp = completion()
    del comp["state"]
    comp["report_path"] = ".artifacts/private/report-body-secret"
    result = build(source(completions=[comp]))
    assert "completion-not-confirmed-success" in codes(result)
    assert not any(line.startswith("HANDOFF") for line in evaluate(result))
    assert "report-body-secret" not in repr(result)


def test_missing_assignment_means_completion_has_no_current_authority():
    result = build(source(assignments=[]))
    assert codes(result) == ["completion-without-current-assignment"]
    lines = evaluate(result)
    assert lines == ["UNKNOWN worker=dev-cloud1 owner=dev-sol1 reason=missing-current-assignment-evidence"]


def test_partial_completion_is_rejected_without_handoff():
    comp = completion()
    del comp["assignment_id"]
    result = build(source(completions=[comp]))
    assert codes(result) == ["malformed-completion-record"]
    assert not any(line.startswith("HANDOFF") for line in evaluate(result))


def test_failed_blocked_or_uncertain_report_is_not_completion():
    for state in ("failed", "blocked", "uncertain"):
        result = build(source(completions=[completion(state=state)]))
        assert codes(result) == ["completion-not-confirmed-success"], state
        assert not any(line.startswith("HANDOFF") for line in evaluate(result))


def test_identity_mismatches_reject_completion_without_choosing_it():
    mutations = [
        ("task_id", "Q-OTHER"), ("worker", "dev-cloud2"), ("owner", "dev-sol2"),
        ("assignment_id", "a-other"), ("generation", 1), ("terminal_created_ms", 1001),
        ("terminal_turn", 8),
    ]
    for key, value in mutations:
        comp = completion()
        comp[key] = value
        result = build(source(completions=[comp]))
        assert not any(line.startswith("HANDOFF") for line in evaluate(result)), key
        assert codes(result), key


def test_bool_identity_aliases_are_rejected_exactly():
    for key in ("generation", "turn", "terminal_turn"):
        comp = completion()
        comp[key] = True if key != "generation" else True
        result = build(source(completions=[comp]))
        assert codes(result) == ["malformed-completion-record"]
        assert not any(line.startswith("HANDOFF") for line in evaluate(result))


def test_stale_worker_report_after_reassignment_does_not_complete_new_generation():
    result = build(source(assignments=[assignment(generation=3)], completions=[completion(generation=2)]))
    assert codes(result) == ["completion-generation-mismatch"]
    lines = evaluate(result)
    assert lines[0].startswith("UNKNOWN worker=dev-cloud1")
    assert not any(line.startswith("HANDOFF") for line in lines)


def test_valid_current_completion_survives_alongside_stale_reassigned_report():
    valid = completion(generation=3)
    stale = completion(generation=2)
    result = build(source(assignments=[assignment(generation=3)], completions=[valid, stale]))
    assert "completion-generation-mismatch" in codes(result)
    assert evaluate(result) == [
        "HANDOFF worker=dev-cloud1 owner=dev-sol1 lead=dev-astra completed=Q-100 "
        "action=assign next approved queued work or ask owner to select next unit"
    ]


def test_conflicting_current_assignments_are_not_chosen_between():
    first = assignment()
    second = assignment(assignment_id="a-101", generation=3)
    result = build(source(assignments=[first, second], completions=[]))
    assert codes(result) == ["conflicting-current-assignments", "conflicting-current-assignments"]
    assert not any(line.startswith("HANDOFF") for line in evaluate(result))


def test_conflicting_valid_completions_are_not_chosen_between():
    first = completion()
    second = completion(reported_at="2026-12-21T09:59:31+00:00")
    result = build(source(completions=[first, second]))
    assert codes(result) == ["conflicting-current-completions"]
    assert not any(line.startswith("HANDOFF") for line in evaluate(result))


def test_stale_capture_is_global_rejection():
    result = build(source(captured_at="2026-12-21T09:40:00+00:00"))
    assert codes(result) == ["stale-capture"]
    assert result["assignments"] == []
    assert result["terminals"] == []


def test_stale_completion_or_stale_record_capture_is_rejected():
    old_completion = completion(reported_at="2026-12-21T09:40:00+00:00")
    result = build(source(completions=[old_completion]))
    assert "stale-completion" in codes(result)
    assert not any(line.startswith("HANDOFF") for line in evaluate(result))

    stale_assignment = assignment()
    stale_assignment["captured_at"] = "2026-12-21T09:40:00+00:00"
    result = build(source(assignments=[stale_assignment], completions=[]))
    assert "stale-assignment-capture" in codes(result)


def test_future_capture_or_record_is_rejected():
    result = build(source(captured_at="2026-12-21T10:00:01+00:00"))
    assert codes(result) == ["future-capture"]

    future_completion = completion(reported_at="2026-12-21T10:00:01+00:00")
    result = build(source(completions=[future_completion]))
    assert "future-completion" in codes(result)


def test_contradictory_chronology_is_rejected():
    early_report = completion(reported_at="2026-12-21T09:49:59+00:00")
    result = build(source(completions=[early_report]), freshness=900)
    assert "completion-before-assignment" in codes(result)

    bad_capture = completion()
    bad_capture["captured_at"] = "2026-12-21T09:59:29+00:00"
    result = build(source(completions=[bad_capture]))
    assert "completion-capture-before-report" in codes(result)


def test_roster_alias_conflict_rejects_affected_identity_but_unrelated_valid_survives():
    good_terminal = terminal("dev-cloud2", "pane-2")
    conflict_a = terminal("dev-cloud1", "pane-1")
    conflict_b = terminal("dev-cloud1", "pane-other")
    good_assignment = assignment("dev-cloud2", "dev-sol2", task="Q-200", assignment_id="a-200", address="pane-2")
    good_completion = completion("dev-cloud2", "dev-sol2", task="Q-200", assignment_id="a-200", address="pane-2")
    result = build(source(
        roster=[conflict_a, conflict_b, good_terminal],
        assignments=[assignment(), good_assignment],
        completions=[completion(), good_completion],
    ))
    lines = evaluate(result)
    assert any(line.startswith("UNKNOWN worker=dev-cloud1") for line in lines)
    assert any(line.startswith("HANDOFF worker=dev-cloud2 owner=dev-sol2") for line in lines)
    assert sum(line.startswith("HANDOFF") for line in lines) == 1


def test_independent_valid_handoff_survives_rejected_partial_evidence():
    good_terminal = terminal("dev-cloud2", "pane-2")
    good_assignment = assignment("dev-cloud2", "dev-sol2", task="Q-200", assignment_id="a-200", address="pane-2")
    good_completion = completion("dev-cloud2", "dev-sol2", task="Q-200", assignment_id="a-200", address="pane-2")
    partial = completion()
    del partial["generation"]
    result = build(source(
        roster=[terminal(), good_terminal],
        assignments=[assignment(), good_assignment],
        completions=[partial, good_completion],
    ))
    lines = evaluate(result)
    assert any(line.startswith("UNKNOWN worker=dev-cloud1") for line in lines)
    assert any(line.startswith("HANDOFF worker=dev-cloud2 owner=dev-sol2") for line in lines)


def test_active_valid_record_is_active_not_handoff():
    active_terminal = terminal(status="working")
    active = assignment(state="active")
    result = build(source(roster=[active_terminal], assignments=[active], completions=[]))
    assert result["rejections"] == []
    assert evaluate(result) == [
        "ACTIVE worker=dev-cloud1 owner=dev-sol1 lead=dev-astra task=Q-100 reason=current-assignment-active"
    ]


def test_opencode_requires_explicit_current_claim():
    op_terminal = terminal("dev-opencode", "pane-oc")
    op_assignment = assignment("dev-opencode", "dev-sol1", address="pane-oc", claimed=False)
    op_completion = completion("dev-opencode", "dev-sol1", address="pane-oc")
    result = build(source(roster=[op_terminal], assignments=[op_assignment], completions=[op_completion]))
    assert codes(result) == ["completion-without-current-assignment", "missing-current-claim"]
    assert not any(line.startswith("HANDOFF") for line in evaluate(result))

    op_assignment["claimed"] = True
    result = build(source(roster=[op_terminal], assignments=[op_assignment], completions=[op_completion]))
    assert evaluate(result)[0].startswith("HANDOFF worker=dev-opencode")


def test_address_alias_assignment_and_completion_normalize_to_same_terminal():
    row = assignment("pane-1")
    comp = completion("pane-1")
    result = build(source(assignments=[row], completions=[comp]))
    assert evaluate(result)[0].startswith("HANDOFF worker=dev-cloud1")


def test_private_fields_are_not_projected_even_when_malformed():
    row = assignment()
    row["body"] = "private assignment body"
    row["nested"] = {"text": "private nested"}
    comp = completion()
    comp["text"] = "private completion body"
    result = build(source(assignments=[row], completions=[comp]))
    assert "private assignment body" not in repr(result)
    assert "private completion body" not in repr(result)
    assert "private nested" not in repr(result)


def test_missing_terminal_evidence_rejects_assignment_without_filling_defaults():
    row = assignment()
    del row["terminal_created_ms"]
    result = build(source(assignments=[row], completions=[]))
    assert codes(result) == ["malformed-assignment-record"]
    lines = evaluate(result)
    assert lines == ["UNKNOWN worker=dev-cloud1 owner=dev-sol1 reason=missing-current-assignment-evidence"]


def test_naive_and_malformed_timestamps_are_rejected():
    row = assignment()
    row["assigned_at"] = "2026-12-21 09:50:00"
    result = build(source(assignments=[row], completions=[]))
    assert codes(result) == ["malformed-assignment-record"]

    comp = completion(reported_at="not-a-time")
    result = build(source(completions=[comp]))
    assert codes(result) == ["malformed-completion-record"]


def test_failed_conflicting_completion_for_same_assignment_blocks_even_valid_success():
    valid = completion()
    failed = completion(state="failed")
    result = build(source(completions=[valid, failed]))
    assert "conflicting-current-completions" in codes(result)
    assert not any(line.startswith("HANDOFF") for line in evaluate(result))


def test_successor_evidence_is_not_dropped_into_a_handoff():
    row = assignment()
    row["successor"] = {"task_id": "Q-200", "state": "accepted"}
    result = build(source(assignments=[row]))
    assert "unsupported-successor-evidence" in codes(result)
    assert not any(line.startswith("HANDOFF") for line in evaluate(result))


def test_parked_metadata_is_validated_and_allowlisted():
    row = assignment(state="parked")
    row["parked"] = {"current": True, "note": "private parking note"}
    result = build(source(roster=[terminal(status="idle")], assignments=[row], completions=[]))
    assert result["rejections"] == []
    assert result["assignments"][0]["parked"] == {"current": True}
    assert "private parking note" not in repr(result)
    assert evaluate(result) == ["PARKED worker=dev-cloud1 reason=deliberately-parked-no-action"]

    row["parked"] = {"current": "yes", "note": "private parking note"}
    result = build(source(assignments=[row], completions=[]))
    assert "malformed-parked-evidence" in codes(result)
    assert "private parking note" not in repr(result)


def test_completion_must_be_strictly_after_assignment_and_exact_boundaries_count():
    same_time = completion(reported_at=ASSIGNED)
    result = build(source(completions=[same_time]), freshness=900)
    assert "completion-before-assignment" in codes(result)
    assert not any(line.startswith("HANDOFF") for line in evaluate(result))

    boundary_assignment = assignment()
    boundary_assignment["assigned_at"] = "2026-12-21T09:49:59+00:00"
    boundary_assignment["captured_at"] = "2026-12-21T09:50:00+00:00"
    boundary_completion = completion(reported_at="2026-12-21T09:50:00+00:00")
    boundary_completion["captured_at"] = "2026-12-21T09:50:00+00:00"
    result = build(source(assignments=[boundary_assignment], completions=[boundary_completion]))
    assert result["rejections"] == []
    assert evaluate(result)[0].startswith("HANDOFF worker=dev-cloud1")

    boundary_completion["reported_at"] = "2026-12-21T09:49:59.999999+00:00"
    result = build(source(assignments=[boundary_assignment], completions=[boundary_completion]))
    assert "stale-completion" in codes(result) or "completion-before-assignment" in codes(result)


def test_completion_contradicting_active_assignment_taints_identity_no_active_or_handoff():
    active = assignment(state="active")
    result = build(source(roster=[terminal(status="working")], assignments=[active], completions=[completion()]))
    assert "completion-contradicts-assignment-state" in codes(result)
    lines = evaluate(result)
    assert lines == ["UNKNOWN worker=dev-cloud1 owner=dev-sol1 reason=missing-current-assignment-evidence"]


def test_zero_terminal_incarnation_is_not_positive_binding_evidence():
    zero_terminal = terminal(created_ms=0)
    row = assignment(created_ms=0)
    comp = completion(created_ms=0)
    result = build(source(roster=[zero_terminal], assignments=[row], completions=[comp]))
    assert "malformed-roster-row" in codes(result) or "terminal-incarnation-mismatch" in codes(result)
    assert not any(line.startswith("HANDOFF") for line in evaluate(result))


def test_roster_status_is_fixed_safe_metadata_not_private_text():
    bad = terminal(status="private status body")
    result = build(source(roster=[bad], assignments=[], completions=[]))
    assert codes(result) == ["malformed-roster-row"]
    assert "private status body" not in repr(result)


def test_adapter_does_not_mutate_supplied_source_records():
    src = source()
    before = copy.deepcopy(src)
    result = build(src)
    assert src == before
    assert result["assignments"] is not src["assignments"]


def test_current_parked_evidence_contradicting_active_assignment_rejected_before_projection():
    row = assignment(state="active")
    row["parked"] = {"current": True}
    result = build(source(roster=[terminal(status="working")], assignments=[row], completions=[]))
    assert codes(result) == ["parked-status-contradicted"]
    assert evaluate(result) == ["UNKNOWN worker=dev-cloud1 owner=dev-sol1 reason=missing-current-assignment-evidence"]


def test_session_and_pid_incarnation_evidence_must_match_when_roster_supplies_it():
    bound_terminal = terminal()
    bound_terminal["session_id"] = "session-1"
    bound_terminal["pid"] = 1234
    row = assignment()
    comp = completion()
    result = build(source(roster=[bound_terminal], assignments=[row], completions=[comp]))
    assert "terminal-incarnation-mismatch" in codes(result)
    assert not any(line.startswith("HANDOFF") for line in evaluate(result))

    row["terminal_session_id"] = "session-1"
    row["terminal_pid"] = 1234
    comp["terminal_session_id"] = "session-1"
    comp["terminal_pid"] = 1234
    result = build(source(roster=[bound_terminal], assignments=[row], completions=[comp]))
    assert result["rejections"] == []
    assert evaluate(result)[0].startswith("HANDOFF worker=dev-cloud1")

    comp["terminal_pid"] = 1235
    result = build(source(roster=[bound_terminal], assignments=[row], completions=[comp]))
    assert "terminal-incarnation-mismatch" in codes(result)
    assert not any(line.startswith("HANDOFF") for line in evaluate(result))


def test_raw_hc_roster_field_names_are_accepted_without_private_payloads():
    raw_terminal = {
        "name": "dev-cloud1", "pane_id": "pane-1", "agent_status": "idle",
        "turn": 7, "created_ms": 1000, "screen": "private terminal text",
    }
    result = build(source(roster=[raw_terminal]))
    assert result["rejections"] == []
    assert evaluate(result)[0].startswith("HANDOFF worker=dev-cloud1")
    assert "private terminal text" not in repr(result)


def test_semantically_identical_recaptures_dedupe_instead_of_conflicting():
    first_assignment = assignment()
    second_assignment = assignment()
    second_assignment["captured_at"] = "2026-12-21T09:59:51+00:00"
    first_completion = completion()
    second_completion = completion(state="success")
    second_completion["captured_at"] = "2026-12-21T09:59:51+00:00"
    result = build(source(
        captured_at="2026-12-21T09:59:52+00:00",
        assignments=[first_assignment, second_assignment],
        completions=[first_completion, second_completion],
    ))
    assert result["rejections"] == []
    assert len(result["assignments"]) == 1
    assert evaluate(result)[0].startswith("HANDOFF worker=dev-cloud1")


def test_malformed_roster_row_taints_only_identifiable_same_terminal():
    malformed = {"name": "dev-cloud1", "status": "idle", "turn": 7}
    good_terminal = terminal("dev-cloud2", "pane-2")
    good_assignment = assignment("dev-cloud2", "dev-sol2", task="Q-200", assignment_id="a-200", address="pane-2")
    good_completion = completion("dev-cloud2", "dev-sol2", task="Q-200", assignment_id="a-200", address="pane-2")
    result = build(source(
        roster=[terminal(), malformed, good_terminal],
        assignments=[assignment(), good_assignment],
        completions=[completion(), good_completion],
    ))
    assert "malformed-roster-row" in codes(result)
    lines = evaluate(result)
    assert any(line.startswith("UNKNOWN worker=dev-cloud1") for line in lines)
    assert any(line.startswith("HANDOFF worker=dev-cloud2") for line in lines)
    assert sum(line.startswith("HANDOFF") for line in lines) == 1


def test_malformed_current_assignment_taints_same_worker_but_not_unrelated_valid():
    malformed = assignment()
    del malformed["generation"]
    good_terminal = terminal("dev-cloud2", "pane-2")
    good_assignment = assignment("dev-cloud2", "dev-sol2", task="Q-200", assignment_id="a-200", address="pane-2")
    good_completion = completion("dev-cloud2", "dev-sol2", task="Q-200", assignment_id="a-200", address="pane-2")
    result = build(source(
        roster=[terminal(), good_terminal],
        assignments=[assignment(), malformed, good_assignment],
        completions=[completion(), good_completion],
    ))
    assert "malformed-assignment-record" in codes(result)
    lines = evaluate(result)
    assert not any(line.startswith("HANDOFF worker=dev-cloud1") for line in lines)
    assert any(line.startswith("UNKNOWN worker=dev-cloud1") for line in lines)
    assert any(line.startswith("HANDOFF worker=dev-cloud2") for line in lines)


def q2346_seat(worker, owner, task, pane, generation, turn):
    term = terminal(worker, pane, status="idle", turn=turn, created_ms=1000)
    row = assignment(worker, owner, task=task, assignment_id="a-" + task, generation=generation, turn=turn, address=pane)
    row["assigned_at"] = "2026-12-21T09:55:00+00:00"
    comp = completion(worker, owner, task=task, assignment_id="a-" + task, generation=generation, turn=turn, address=pane)
    return term, row, comp


def q2346_two_seat_source():
    t1, a1, c1 = q2346_seat("dev-cloud1", "dev-sol1", "Q-101", "pane-1", 3, 8)
    t2, a2, c2 = q2346_seat("dev-cloud2", "dev-sol2", "Q-202", "pane-2", 5, 9)
    return source(roster=[t1, t2], assignments=[a1, a2], completions=[c1, c2]), (t1, a1, c1), (t2, a2, c2)


def assert_q2346_only_second_handoff(result):
    lines = evaluate(result)
    assert not any(line.startswith("HANDOFF worker=dev-cloud1") for line in lines)
    assert any(line.startswith("HANDOFF worker=dev-cloud2 owner=dev-sol2") for line in lines)
    assert result["rejections"]


def test_q2346_good_two_seat_control_both_handoff():
    src, _, _ = q2346_two_seat_source()
    result = build(src)
    assert result["rejections"] == []
    lines = evaluate(result)
    assert sum(line.startswith("HANDOFF") for line in lines) == 2


def test_q2346_malformed_assignment_state_never_crashes_or_hides_second_handoff():
    for bad_state in ([], {}, None, 1, True):
        src, (_, row, _), _ = q2346_two_seat_source()
        row["state"] = bad_state
        result = build(src)
        assert "malformed-assignment-record" in codes(result)
        assert_q2346_only_second_handoff(result)


def test_q2346_malformed_completion_state_never_crashes_or_hides_second_handoff():
    for bad_state in ([], {}, None, 1, True):
        src, (_, _, comp), _ = q2346_two_seat_source()
        comp["state"] = bad_state
        result = build(src)
        assert codes(result)
        assert_q2346_only_second_handoff(result)


def test_q2346_malformed_completion_same_identity_cannot_be_filtered_away():
    src, (_, _, comp), _ = q2346_two_seat_source()
    malformed = copy.deepcopy(comp)
    malformed["state"] = {}
    src["completions"][0] = comp
    src["completions"].insert(1, malformed)
    result = build(src)
    assert "conflicting-current-completions" in codes(result)
    assert_q2346_only_second_handoff(result)


def test_q2346_far_future_terminal_creation_rejected_even_when_all_bound_fields_match():
    src, (term, row, comp), _ = q2346_two_seat_source()
    future_ms = 9999999999999
    term["created_ms"] = future_ms
    row["terminal_created_ms"] = future_ms
    comp["terminal_created_ms"] = future_ms
    result = build(src)
    assert "future-terminal-incarnation" in codes(result)
    assert_q2346_only_second_handoff(result)


def test_q2346_terminal_creation_must_precede_assignment_and_report():
    src, (term, row, comp), _ = q2346_two_seat_source()
    assigned_ms = int(dt.datetime.fromisoformat(row["assigned_at"]).timestamp() * 1000)
    creation = assigned_ms + 1
    term["created_ms"] = creation
    row["terminal_created_ms"] = creation
    comp["terminal_created_ms"] = creation
    result = build(src)
    assert "future-terminal-incarnation" in codes(result)
    assert_q2346_only_second_handoff(result)


def test_q2346_terminal_creation_exact_assignment_millisecond_boundary_is_valid():
    src, (term, row, comp), _ = q2346_two_seat_source()
    boundary = int(dt.datetime.fromisoformat(row["assigned_at"]).timestamp() * 1000)
    term["created_ms"] = boundary
    row["terminal_created_ms"] = boundary
    comp["terminal_created_ms"] = boundary
    result = build(src)
    assert result["rejections"] == []
    assert sum(line.startswith("HANDOFF") for line in evaluate(result)) == 2


def test_q2346_dead_terminal_lifecycle_rejected_despite_idle_status():
    for dead in ("dead", "closed", "exited", "missing"):
        src, (term, _, _), _ = q2346_two_seat_source()
        term["state"] = dead
        result = build(src)
        assert "invalid-terminal-lifecycle" in codes(result)
        assert_q2346_only_second_handoff(result)


def test_q2346_simultaneous_status_and_agent_status_disagreement_rejected():
    src, (term, _, _), _ = q2346_two_seat_source()
    term["status"] = "idle"
    term["agent_status"] = "blocked"
    result = build(src)
    assert "terminal-status-contradiction" in codes(result)
    assert_q2346_only_second_handoff(result)


def test_q2346_equal_status_forms_and_live_idle_are_positive_controls():
    src, (term, _, _), _ = q2346_two_seat_source()
    term["agent_status"] = "idle"
    term["state"] = "live"
    result = build(src)
    assert result["rejections"] == []
    assert sum(line.startswith("HANDOFF") for line in evaluate(result)) == 2


def test_q2346_malformed_status_and_lifecycle_values_rejected():
    for key, value in (("status", "private malformed text"), ("agent_status", "private malformed text"), ("state", "unknown"), ("state", [])):
        src, (term, _, _), _ = q2346_two_seat_source()
        if key == "status":
            term.pop("agent_status", None)
        term[key] = value
        result = build(src)
        assert codes(result)
        assert_q2346_only_second_handoff(result)
        assert "private malformed text" not in repr(result)


def test_q2346_equal_address_and_pane_id_positive_control():
    src, (term, _, _), _ = q2346_two_seat_source()
    term["pane_id"] = "pane-1"
    result = build(src)
    assert result["rejections"] == []
    assert sum(line.startswith("HANDOFF") for line in evaluate(result)) == 2


def test_q2346_contradictory_address_and_pane_id_rejected_without_affecting_independent_seat():
    src, (term, _, _), _ = q2346_two_seat_source()
    term["pane_id"] = "pane-other"
    result = build(src)
    assert "terminal-address-contradiction" in codes(result)
    assert_q2346_only_second_handoff(result)


def test_q2346_contradictory_alias_naming_other_terminal_taints_that_collision():
    src, (term, _, _), _ = q2346_two_seat_source()
    term["pane_id"] = "pane-2"
    result = build(src)
    assert "terminal-address-contradiction" in codes(result)
    lines = evaluate(result)
    assert not any(line.startswith("HANDOFF") for line in lines)
    assert any(line.startswith("UNKNOWN worker=dev-cloud2") for line in lines)


def test_q2346_valid_capture_times_may_differ_by_one_second():
    src, (_, row, comp), _ = q2346_two_seat_source()
    row["captured_at"] = "2026-12-21T09:59:49+00:00"
    comp["captured_at"] = "2026-12-21T09:59:50+00:00"
    result = build(src)
    assert result["rejections"] == []
    assert sum(line.startswith("HANDOFF") for line in evaluate(result)) == 2


def test_q2346_invalid_but_identifiable_terminal_remains_unknown_visible():
    for mutate in (
        lambda term: term.__setitem__("state", "dead"),
        lambda term: term.__setitem__("agent_status", "blocked"),
    ):
        src, _, _ = q2346_two_seat_source()
        mutate(src["roster"][0])
        result = build(src)
        lines = evaluate(result)
        assert any(line.startswith("UNKNOWN worker=dev-cloud1") for line in lines)
        assert_q2346_only_second_handoff(result)


def test_q2346_explicit_null_or_malformed_alternate_fields_are_not_silently_preferred():
    for key, value in (("address", None), ("pane_id", None), ("agent_status", None), ("status", None)):
        src, (term, _, _), _ = q2346_two_seat_source()
        if key in ("address", "pane_id"):
            term["address"] = "pane-1"
            term["pane_id"] = "pane-1"
        else:
            term["status"] = "idle"
            term["agent_status"] = "idle"
        term[key] = value
        result = build(src)
        assert codes(result)
        assert_q2346_only_second_handoff(result)


def q2352_worker_lines(lines, worker):
    return [line for line in lines if line.startswith("UNKNOWN worker=" + worker) or line.startswith("HANDOFF worker=" + worker)]


def test_q2352_active_idle_reproduction_preserves_checker_contradiction_and_independent_handoff():
    src, (term, _, _), _ = q2346_two_seat_source()
    valid = build(copy.deepcopy(src))
    direct = {key: copy.deepcopy(valid[key]) for key in ("snapshot_time", "terminals", "assignments")}
    direct_terminal = next(row for row in direct["terminals"] if row["name"] == "dev-cloud1")
    direct_terminal["state"] = "active"
    direct_lines = evaluate_snapshot(direct, stale_seconds=600)
    assert any("terminal-state-unknown" in line for line in q2352_worker_lines(direct_lines, "dev-cloud1"))

    term["state"] = "active"
    result = build(src)
    lines = evaluate(result)
    assert "terminal-lifecycle-status-contradiction" in codes(result)
    assert q2352_worker_lines(lines, "dev-cloud1") == q2352_worker_lines(direct_lines, "dev-cloud1")
    assert_q2346_only_second_handoff(result)


def test_q2352_supported_lifecycle_status_pairs_match_checker_observable_actions():
    cases = (
        ("live", "idle", True, False),
        ("open", "idle", True, False),
        ("live", "done", True, False),
        ("active", "working", False, False),
        ("active", "idle", False, True),
        ("active", "done", False, True),
    )
    for lifecycle_key in ("state", "lifecycle"):
        for lifecycle, status, cloud1_handoff, contradiction in cases:
            src, (term, _, _), _ = q2346_two_seat_source()
            term[lifecycle_key] = lifecycle
            term["status"] = status
            result = build(src)
            lines = evaluate(result)
            assert any(line.startswith("HANDOFF worker=dev-cloud2") for line in lines), (lifecycle_key, lifecycle, status)
            assert any(line.startswith("HANDOFF worker=dev-cloud1") for line in lines) is cloud1_handoff, (lifecycle_key, lifecycle, status)
            assert ("terminal-lifecycle-status-contradiction" in codes(result)) is contradiction, (lifecycle_key, lifecycle, status)


def test_q2352_compatible_active_working_retains_active_assignment_no_handoff():
    for lifecycle_key in ("state", "lifecycle"):
        src, (term, row, _), (_, row2, comp2) = q2346_two_seat_source()
        term["status"] = "working"
        term[lifecycle_key] = "active"
        row["state"] = "active"
        src["assignments"] = [row, row2]
        src["completions"] = [comp2]
        result = build(src)
        assert result["rejections"] == []
        lines = evaluate(result)
        assert any(line.startswith("ACTIVE worker=dev-cloud1") for line in lines)
        assert not any(line.startswith("HANDOFF worker=dev-cloud1") for line in lines)
        assert any(line.startswith("HANDOFF worker=dev-cloud2") for line in lines)


def test_q2352_raw_lifecycle_alias_positive_controls_remain_safe():
    src, (term, _, _), _ = q2346_two_seat_source()
    term["pane_id"] = term.pop("address")
    term["agent_status"] = term.pop("status")
    term["lifecycle"] = "live"
    result = build(src)
    assert result["rejections"] == []
    assert sum(line.startswith("HANDOFF") for line in evaluate(result)) == 2


def test_q2352_simultaneous_state_and_lifecycle_contradiction_is_not_discarded():
    for state, lifecycle in (("live", "active"), ("active", "live"), ("open", "active")):
        src, (term, _, _), _ = q2346_two_seat_source()
        term["state"] = state
        term["lifecycle"] = lifecycle
        result = build(src)
        assert "terminal-lifecycle-contradiction" in codes(result)
        assert_q2346_only_second_handoff(result)


def test_q2352_malformed_lifecycle_alias_values_fail_closed():
    for lifecycle_key in ("state", "lifecycle"):
        for value in (None, [], {}, 1, True, "private unsupported lifecycle"):
            src, (term, _, _), _ = q2346_two_seat_source()
            term[lifecycle_key] = value
            result = build(src)
            assert codes(result)
            assert_q2346_only_second_handoff(result)
            assert "private unsupported lifecycle" not in repr(result)
