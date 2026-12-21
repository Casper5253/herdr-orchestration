import copy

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
    }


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
    result = build(source(completions=[early_report]))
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
    assert codes(result) == ["missing-current-claim"]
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
