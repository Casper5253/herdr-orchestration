import copy

from tools.handoff_records import build_handoff_records
from tools.handoff_snapshot import build_snapshot
from tools.handoff_status import evaluate_snapshot

CLOCK = "2026-12-21T10:00:00+00:00"
CAPTURED = "2026-12-21T09:59:50+00:00"
ASSIGNED = "2026-12-21T09:50:00+00:00"
REPORTED = "2026-12-21T09:59:30+00:00"


def terminal(name="dev-cloud1", address="pane-1", *, status="idle", turn=8, created_ms=1000):
    return {"name": name, "address": address, "status": status, "turn": turn, "created_ms": created_ms}


def assignment_record(worker="dev-cloud1", owner="dev-sol1", *, task="Q-100", assignment_id="a-100",
                      generation=2, address="pane-1", created_ms=1000, dispatch_turn=7, observed_turn=8,
                      state="completed"):
    return {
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
        "dispatch_turn": dispatch_turn,
        "observed_turn": observed_turn,
    }


def approval(worker="dev-sol1", task="Q-100", assignment_id="a-100"):
    return {
        "kind": "lead-verified-success",
        "verifier": worker,
        "evidence_ref": "proof-" + task + "-" + assignment_id,
    }


def completion_record(worker="dev-cloud1", owner="dev-sol1", *, task="Q-100", assignment_id="a-100",
                      generation=2, address="pane-1", created_ms=1000, completion_turn=8, observed_turn=8):
    return {
        "task_id": task,
        "worker": worker,
        "owner": owner,
        "assignment_id": assignment_id,
        "generation": generation,
        "approval": approval(owner, task, assignment_id),
        "reported_at": REPORTED,
        "captured_at": CAPTURED,
        "terminal_name": worker if worker.startswith("dev-") else "dev-cloud1",
        "terminal_address": address,
        "terminal_created_ms": created_ms,
        "completion_turn": completion_turn,
        "observed_turn": observed_turn,
    }


def record_input(roster=None, assignments=None, completions=None, captured_at=CAPTURED):
    return {
        "captured_at": captured_at,
        "roster": roster if roster is not None else [terminal()],
        "assignments": assignments if assignments is not None else [assignment_record()],
        "completions": completions if completions is not None else [completion_record()],
    }


def produce(data, clock=CLOCK, freshness=600):
    return build_handoff_records(data, clock=clock, freshness_seconds=freshness)


def adapter_result(produced):
    return build_snapshot(produced["source"], clock=CLOCK, freshness_seconds=600)


def evaluate(produced):
    result = adapter_result(produced)
    return evaluate_snapshot({key: result[key] for key in ("snapshot_time", "terminals", "assignments")}, stale_seconds=600), result


def rejection_codes(produced):
    return [row["code"] for row in produced["rejections"]]


def test_accepted_distinct_dispatch_and_completion_turns_produce_exact_handoff():
    produced = produce(record_input())
    assert produced["rejections"] == []
    assignment = produced["source"]["assignments"][0]
    completion = produced["source"]["completions"][0]
    assert assignment["terminal_turn"] == 8
    assert "dispatch_turn" not in assignment
    assert completion["turn"] == 8
    assert completion["terminal_turn"] == 8
    assert "approval" not in completion
    assert "evidence_ref" not in repr(completion)

    adapted = adapter_result(produced)
    assert adapted["rejections"] == []
    lines, _ = evaluate(produced)
    assert lines == [
        "HANDOFF worker=dev-cloud1 owner=dev-sol1 lead=dev-astra completed=Q-100 "
        "action=assign next approved queued work or ask owner to select next unit"
    ]


def test_same_turn_explicit_dispatch_and_completion_proof_is_valid():
    row = assignment_record(dispatch_turn=8, observed_turn=8)
    comp = completion_record(completion_turn=8, observed_turn=8)
    produced = produce(record_input(assignments=[row], completions=[comp]))
    assert produced["rejections"] == []
    lines, _ = evaluate(produced)
    assert lines[0].startswith("HANDOFF worker=dev-cloud1")


def test_semantically_identical_recaptures_dedupe_without_duplicate_handoff():
    row1 = assignment_record()
    row2 = copy.deepcopy(row1)
    row2["captured_at"] = "2026-12-21T09:59:49+00:00"
    comp1 = completion_record()
    comp2 = copy.deepcopy(comp1)
    comp2["captured_at"] = "2026-12-21T09:59:49+00:00"
    produced = produce(record_input(assignments=[row1, row2], completions=[comp1, comp2]))
    assert produced["rejections"] == []
    assert len(produced["source"]["assignments"]) == 1
    assert len(produced["source"]["completions"]) == 1
    lines, _ = evaluate(produced)
    assert sum(line.startswith("HANDOFF") for line in lines) == 1


def test_reassigned_prior_success_same_worker_and_task_is_not_current_completion():
    comp = completion_record(assignment_id="old-a", generation=1)
    produced = produce(record_input(completions=[comp]))
    assert "completion-without-current-assignment" in rejection_codes(produced) or "completion-identity-mismatch" in rejection_codes(produced)
    lines, _ = evaluate(produced)
    assert not any(line.startswith("HANDOFF") for line in lines)


def test_missing_invalid_or_failed_approval_never_becomes_success():
    for mutate in (
        lambda comp: comp.pop("approval"),
        lambda comp: comp.__setitem__("approval", {"kind": "lead-verified-failure", "verifier": "dev-sol1", "evidence_ref": "proof-1"}),
        lambda comp: comp.__setitem__("approval", {"kind": "lead-verified-success", "verifier": "dev-sol1"}),
        lambda comp: comp.__setitem__("approval", "dev-sol1"),
    ):
        comp = completion_record()
        mutate(comp)
        produced = produce(record_input(completions=[comp]))
        assert rejection_codes(produced)
        assert not produced["source"]["completions"]
        lines, _ = evaluate(produced)
        assert not any(line.startswith("HANDOFF") for line in lines)


def test_transport_only_success_and_report_file_only_are_not_authority_or_private_output():
    comp = completion_record()
    del comp["approval"]
    comp["transport_state"] = "delivered"
    comp["report_path"] = ".artifacts/private/report-body-secret"
    comp["body"] = "private completion body"
    produced = produce(record_input(completions=[comp]))
    assert rejection_codes(produced)
    assert not produced["source"]["completions"]
    assert "report-body-secret" not in repr(produced)
    assert "private completion body" not in repr(produced)
    lines, _ = evaluate(produced)
    assert not any(line.startswith("HANDOFF") for line in lines)


def test_wrong_completion_identity_never_produces_handoff():
    mutations = [
        ("task_id", "Q-other"), ("worker", "dev-cloud2"), ("owner", "dev-sol2"),
        ("assignment_id", "a-other"), ("generation", 1), ("completion_turn", 7),
        ("observed_turn", 7), ("terminal_created_ms", 1001), ("terminal_address", "pane-other"),
    ]
    for key, value in mutations:
        comp = completion_record()
        comp[key] = value
        produced = produce(record_input(completions=[comp]))
        assert rejection_codes(produced), key
        lines, _ = evaluate(produced)
        assert not any(line.startswith("HANDOFF") for line in lines), key


def test_session_and_pid_binding_must_match_explicitly_when_supplied():
    bound_terminal = terminal()
    bound_terminal["session_id"] = "session-1"
    bound_terminal["pid"] = 4321
    row = assignment_record()
    comp = completion_record()
    for record in (row, comp):
        record["terminal_session_id"] = "session-1"
        record["terminal_pid"] = 4321
    produced = produce(record_input(roster=[bound_terminal], assignments=[row], completions=[comp]))
    assert produced["rejections"] == []
    lines, _ = evaluate(produced)
    assert lines[0].startswith("HANDOFF worker=dev-cloud1")

    comp["terminal_pid"] = 4322
    produced = produce(record_input(roster=[bound_terminal], assignments=[row], completions=[comp]))
    assert rejection_codes(produced)
    lines, _ = evaluate(produced)
    assert not any(line.startswith("HANDOFF") for line in lines)


def test_absent_dead_or_contradictory_terminal_never_produces_handoff():
    produced = produce(record_input(roster=[]))
    lines, _ = evaluate(produced)
    assert not any(line.startswith("HANDOFF") for line in lines)

    dead = terminal()
    dead["state"] = "dead"
    produced = produce(record_input(roster=[dead]))
    lines, _ = evaluate(produced)
    assert not any(line.startswith("HANDOFF") for line in lines)

    active_idle = terminal()
    active_idle["state"] = "active"
    produced = produce(record_input(roster=[active_idle]))
    lines, _ = evaluate(produced)
    assert not any(line.startswith("HANDOFF") for line in lines)


def test_conflicting_current_assignments_or_completions_are_not_chosen_between():
    first = assignment_record()
    second = assignment_record(assignment_id="a-101", generation=3)
    produced = produce(record_input(assignments=[first, second], completions=[]))
    assert "conflicting-current-assignments" in rejection_codes(produced)
    assert not produced["source"]["assignments"]

    valid = completion_record()
    conflicting = completion_record()
    conflicting["evidence_note"] = "conflicting"
    conflicting["reported_at"] = "2026-12-21T09:59:31+00:00"
    produced = produce(record_input(completions=[valid, conflicting]))
    assert rejection_codes(produced)
    lines, _ = evaluate(produced)
    assert not any(line.startswith("HANDOFF") for line in lines)


def test_conflicting_completions_differing_only_in_semantics_are_omitted():
    valid = completion_record()
    conflicting = completion_record()
    conflicting["approval"]["evidence_ref"] = "different-proof"
    produced = produce(record_input(completions=[valid, conflicting]))
    assert "conflicting-current-completions" in rejection_codes(produced)
    assert not produced["source"]["completions"]
    lines, _ = evaluate(produced)
    assert not any(line.startswith("HANDOFF") for line in lines)


def test_inconsistent_turn_ordering_and_current_observation_are_rejected():
    cases = []
    row = assignment_record(observed_turn=6)
    cases.append((row, completion_record(), "assignment-turn-order-inconsistent"))
    row = assignment_record()
    comp = completion_record(completion_turn=6, observed_turn=6)
    cases.append((row, comp, "completion-turn-before-dispatch"))
    comp = completion_record(completion_turn=8, observed_turn=9)
    cases.append((row, comp, "completion-observation-mismatch"))
    comp = completion_record(completion_turn=8, observed_turn=8)
    row = assignment_record(observed_turn=9)
    cases.append((row, comp, "completion-current-observation-mismatch"))
    for row, comp, expected in cases:
        produced = produce(record_input(assignments=[row], completions=[comp]))
        assert expected in rejection_codes(produced), (expected, produced["rejections"])
        lines, _ = evaluate(produced)
        assert not any(line.startswith("HANDOFF") for line in lines)


def test_malformed_typed_values_and_exact_json_integer_rules():
    for key, value in (
        ("generation", True), ("generation", 1.0), ("dispatch_turn", True),
        ("observed_turn", -1), ("terminal_created_ms", 0), ("state", []),
    ):
        row = assignment_record()
        row[key] = value
        produced = produce(record_input(assignments=[row], completions=[]))
        assert "malformed-assignment-record" in rejection_codes(produced), key
        assert not produced["source"]["assignments"]

    comp = completion_record()
    comp["generation"] = True
    produced = produce(record_input(completions=[comp]))
    assert "malformed-completion-record" in rejection_codes(produced)
    assert not produced["source"]["completions"]


def test_stale_future_and_inconsistent_chronology_are_rejected_before_projection():
    stale = produce(record_input(captured_at="2026-12-21T09:40:00+00:00"))
    assert "stale-capture" in rejection_codes(stale)

    future = produce(record_input(captured_at="2026-12-21T10:00:01+00:00"))
    assert "future-capture" in rejection_codes(future)

    comp = completion_record()
    comp["reported_at"] = ASSIGNED
    produced = produce(record_input(completions=[comp]))
    assert "completion-before-assignment" in rejection_codes(produced)
    lines, _ = evaluate(produced)
    assert not any(line.startswith("HANDOFF") for line in lines)

    comp = completion_record()
    comp["captured_at"] = "2026-12-21T09:59:29+00:00"
    produced = produce(record_input(completions=[comp]))
    assert "completion-capture-before-report" in rejection_codes(produced)


def q2359_seat(worker, owner, task, pane, generation):
    term = terminal(worker, pane, turn=9 if worker.endswith("cloud2") else 8)
    row = assignment_record(worker, owner, task=task, assignment_id="a-" + task, generation=generation,
                            address=pane, dispatch_turn=7, observed_turn=term["turn"])
    comp = completion_record(worker, owner, task=task, assignment_id="a-" + task, generation=generation,
                             address=pane, completion_turn=term["turn"], observed_turn=term["turn"])
    return term, row, comp


def q2359_two_seat_input():
    t1, a1, c1 = q2359_seat("dev-cloud1", "dev-sol1", "Q-101", "pane-1", 3)
    t2, a2, c2 = q2359_seat("dev-cloud2", "dev-sol2", "Q-202", "pane-2", 5)
    return record_input(roster=[t1, t2], assignments=[a1, a2], completions=[c1, c2]), (t1, a1, c1), (t2, a2, c2)


def test_independent_valid_worker_survives_rejected_sibling_evidence():
    data, (_, _, comp1), _ = q2359_two_seat_input()
    del comp1["approval"]
    produced = produce(data)
    assert rejection_codes(produced)
    lines, _ = evaluate(produced)
    assert not any(line.startswith("HANDOFF worker=dev-cloud1") for line in lines)
    assert any(line.startswith("HANDOFF worker=dev-cloud2 owner=dev-sol2") for line in lines)


def test_malformed_completion_evidence_taints_same_worker_even_when_valid_completion_exists():
    data, (_, _, comp1), _ = q2359_two_seat_input()
    malformed = copy.deepcopy(comp1)
    malformed["generation"] = True
    data["completions"].insert(1, malformed)
    produced = produce(data)
    assert "malformed-completion-record" in rejection_codes(produced)
    lines, _ = evaluate(produced)
    assert not any(line.startswith("HANDOFF worker=dev-cloud1") for line in lines)
    assert any(line.startswith("HANDOFF worker=dev-cloud2") for line in lines)


def test_conflicting_roster_alias_is_left_to_adapter_and_does_not_hide_sibling():
    data, (term1, _, _), _ = q2359_two_seat_input()
    conflict = copy.deepcopy(term1)
    conflict["address"] = "pane-other"
    data["roster"].insert(1, conflict)
    produced = produce(data)
    lines, adapted = evaluate(produced)
    assert "conflicting-roster-identity" in [row["code"] for row in adapted["rejections"]]
    assert not any(line.startswith("HANDOFF worker=dev-cloud1") for line in lines)
    assert any(line.startswith("HANDOFF worker=dev-cloud2") for line in lines)


def test_output_is_deterministic_allowlisted_and_input_is_not_mutated():
    data = record_input()
    data["roster"][0]["screen"] = "private terminal screen"
    data["assignments"][0]["body"] = "private assignment body"
    data["completions"][0]["text"] = "private completion text"
    before = copy.deepcopy(data)
    first = produce(data)
    second = produce(data)
    assert first == second
    assert data == before
    assert set(first) == {"source", "rejections"}
    assert set(first["source"]) == {"captured_at", "roster", "assignments", "completions"}
    assert "private terminal screen" not in repr(first)
    assert "private assignment body" not in repr(first)
    assert "private completion text" not in repr(first)
    assert "proof-Q-100-a-100" not in repr(first["source"])
    lines, _ = evaluate(first)
    assert lines[0].startswith("HANDOFF worker=dev-cloud1")


def test_opencode_explicit_claim_is_projected_but_not_invented():
    term = terminal("dev-opencode", "pane-oc")
    row = assignment_record("dev-opencode", "dev-sol1", address="pane-oc")
    row["claimed"] = True
    comp = completion_record("dev-opencode", "dev-sol1", address="pane-oc")
    produced = produce(record_input(roster=[term], assignments=[row], completions=[comp]))
    assert produced["rejections"] == []
    assert produced["source"]["assignments"][0]["claimed"] is True
    lines, _ = evaluate(produced)
    assert lines[0].startswith("HANDOFF worker=dev-opencode")

    row["claimed"] = False
    produced = produce(record_input(roster=[term], assignments=[row], completions=[comp]))
    lines, _ = evaluate(produced)
    assert not any(line.startswith("HANDOFF") for line in lines)


def test_malformed_roster_public_fields_are_not_copied_as_private_text():
    data = record_input()
    data["roster"][0]["status"] = "private status body"
    produced = produce(data)
    lines, adapted = evaluate(produced)
    assert "private status body" not in repr(adapted)
    assert not any(line.startswith("HANDOFF") for line in lines)


def test_malformed_aliased_worker_evidence_taints_same_terminal():
    data, _, _ = q2359_two_seat_input()
    malformed = completion_record("pane-1", "dev-sol1", task="Q-101", assignment_id="a-Q-101", generation=3,
                                  address="pane-1", completion_turn=8, observed_turn=8)
    malformed["generation"] = True
    data["completions"].insert(1, malformed)
    produced = produce(data)
    lines, _ = evaluate(produced)
    assert not any(line.startswith("HANDOFF worker=dev-cloud1") for line in lines)
    assert any(line.startswith("HANDOFF worker=dev-cloud2") for line in lines)


def test_alias_spelled_semantically_identical_recaptures_dedupe():
    row = assignment_record()
    aliased_row = copy.deepcopy(row)
    aliased_row["worker"] = "pane-1"
    comp = completion_record("pane-1", "dev-sol1", address="pane-1")
    produced = produce(record_input(assignments=[row, aliased_row], completions=[comp]))
    assert produced["rejections"] == []
    assert len(produced["source"]["assignments"]) == 1
    lines, _ = evaluate(produced)
    assert lines[0].startswith("HANDOFF worker=dev-cloud1")


def q2368_seat(worker, owner, task, pane, generation, dispatch_turn, current_turn):
    term = terminal(worker, pane, turn=current_turn)
    term["state"] = "live"
    row = assignment_record(worker, owner, task=task, assignment_id="assign-" + task, generation=generation,
                            address=pane, dispatch_turn=dispatch_turn, observed_turn=current_turn)
    row["assigned_at"] = "2026-12-21T09:55:00+00:00"
    comp = completion_record(worker, owner, task=task, assignment_id="assign-" + task, generation=generation,
                             address=pane, completion_turn=current_turn, observed_turn=current_turn)
    return term, row, comp


def q2368_two_seat_input():
    t1, a1, c1 = q2368_seat("dev-cloud1", "dev-sol1", "Q-101", "pane-1", 3, 7, 8)
    t2, a2, c2 = q2368_seat("dev-cloud2", "dev-sol2", "Q-202", "pane-2", 5, 8, 9)
    return record_input(roster=[t1, t2], assignments=[a1, a2], completions=[c1, c2]), (t1, a1, c1), (t2, a2, c2)


def assert_q2368_only_cloud2_handoff(produced):
    assert rejection_codes(produced)
    lines, _ = evaluate(produced)
    assert not any(line.startswith("HANDOFF worker=dev-cloud1") for line in lines)
    assert any(line.startswith("HANDOFF worker=dev-cloud2 owner=dev-sol2") for line in lines)
    assert sum(line.startswith("HANDOFF") for line in lines) == 1


def test_q2368_exact_two_seat_control_both_handoff():
    data, _, _ = q2368_two_seat_input()
    produced = produce(data)
    assert produced["rejections"] == []
    lines, _ = evaluate(produced)
    assert sum(line.startswith("HANDOFF") for line in lines) == 2


def test_q2368_explicit_failed_or_malformed_completion_outcome_contradicts_approval():
    for outcome in ("failed", "blocked", "uncertain", "mystery", None, [], {}, 1, True):
        data, (_, _, comp), _ = q2368_two_seat_input()
        comp["state"] = outcome
        produced = produce(data)
        assert "completion-outcome-contradiction" in rejection_codes(produced) or "malformed-completion-record" in rejection_codes(produced)
        assert_q2368_only_cloud2_handoff(produced)


def test_q2368_compatible_explicit_completion_success_or_confirmed_is_preserved():
    for outcome in ("success", "confirmed"):
        data, (_, _, comp), _ = q2368_two_seat_input()
        comp["state"] = outcome
        produced = produce(data)
        assert produced["rejections"] == []
        lines, _ = evaluate(produced)
        assert sum(line.startswith("HANDOFF") for line in lines) == 2


def test_q2368_transport_state_does_not_become_completion_outcome_or_approval():
    data, (_, _, comp), _ = q2368_two_seat_input()
    del comp["approval"]
    comp["transport_state"] = "delivered"
    comp["state"] = "success"
    produced = produce(data)
    assert "missing-completion-approval" in rejection_codes(produced)
    assert_q2368_only_cloud2_handoff(produced)


def test_q2368_worker_self_or_unrelated_verifier_is_rejected():
    for verifier in ("dev-cloud1", "dev-sol2", "unrelated-lead"):
        data, (_, _, comp), _ = q2368_two_seat_input()
        comp["approval"]["verifier"] = verifier
        produced = produce(data)
        assert "completion-verifier-mismatch" in rejection_codes(produced)
        assert_q2368_only_cloud2_handoff(produced)


def test_q2368_owner_or_explicit_overseeing_lead_verifier_is_valid_without_inventing_lead():
    data, (_, row, comp), _ = q2368_two_seat_input()
    comp["approval"]["verifier"] = "dev-astra"
    produced = produce(data)
    assert produced["rejections"] == []
    assert sum(line.startswith("HANDOFF") for line in evaluate(produced)[0]) == 2

    data, (_, row, comp), _ = q2368_two_seat_input()
    del row["lead"]
    comp["approval"]["verifier"] = "dev-sol1"
    produced = produce(data)
    assert produced["rejections"] == []
    assert sum(line.startswith("HANDOFF") for line in evaluate(produced)[0]) == 2


def test_q2368_partial_assignment_missing_worker_still_taints_correlated_identity():
    for reverse in (False, True):
        data, (_, row, _), _ = q2368_two_seat_input()
        partial = copy.deepcopy(row)
        partial["generation"] = 4
        del partial["worker"]
        if reverse:
            data["assignments"].insert(0, partial)
        else:
            data["assignments"].append(partial)
        produced = produce(data)
        assert "malformed-assignment-record" in rejection_codes(produced)
        assert_q2368_only_cloud2_handoff(produced)


def test_q2368_assignment_binding_without_terminal_or_worker_can_identify_affected_seat():
    data, (_, row, _), _ = q2368_two_seat_input()
    partial = copy.deepcopy(row)
    partial["generation"] = 4
    for key in ("worker", "terminal_name", "terminal_address"):
        del partial[key]
    data["assignments"].append(partial)
    produced = produce(data)
    assert "malformed-assignment-record" in rejection_codes(produced)
    assert_q2368_only_cloud2_handoff(produced)


def test_q2368_conflicting_partial_assignment_references_hold_all_pointed_seats():
    data, (_, row, _), (_, row2, _) = q2368_two_seat_input()
    partial = copy.deepcopy(row)
    del partial["worker"]
    partial["terminal_address"] = "pane-1"
    partial["assignment_id"] = row2["assignment_id"]
    partial["task_id"] = row2["task_id"]
    data["assignments"].append(partial)
    produced = produce(data)
    lines, _ = evaluate(produced)
    assert not any(line.startswith("HANDOFF") for line in lines)


def test_q2368_unattributed_malformed_assignment_does_not_global_taint():
    data, _, _ = q2368_two_seat_input()
    data["assignments"].append({"state": []})
    produced = produce(data)
    assert "malformed-assignment-record" in rejection_codes(produced)
    lines, _ = evaluate(produced)
    assert sum(line.startswith("HANDOFF") for line in lines) == 2


def test_q2368_partial_completion_missing_worker_and_approval_still_taints_correlated_identity():
    for reverse in (False, True):
        data, (_, _, comp), _ = q2368_two_seat_input()
        partial = copy.deepcopy(comp)
        del partial["worker"]
        del partial["approval"]
        if reverse:
            data["completions"].insert(0, partial)
        else:
            data["completions"].append(partial)
        produced = produce(data)
        assert rejection_codes(produced)
        assert_q2368_only_cloud2_handoff(produced)


def test_q2368_partial_completion_alias_and_same_assignment_binding_are_attributed():
    data, (_, _, comp), _ = q2368_two_seat_input()
    aliased = copy.deepcopy(comp)
    del aliased["worker"]
    del aliased["approval"]
    aliased["terminal_name"] = "dev-cloud1"
    aliased["terminal_address"] = "pane-1"
    data["completions"].append(aliased)
    produced = produce(data)
    assert_q2368_only_cloud2_handoff(produced)

    data, (_, _, comp), _ = q2368_two_seat_input()
    bound = copy.deepcopy(comp)
    del bound["worker"]
    del bound["approval"]
    for key in ("terminal_name", "terminal_address"):
        del bound[key]
    data["completions"].append(bound)
    produced = produce(data)
    assert_q2368_only_cloud2_handoff(produced)


def test_q2368_unattributed_malformed_completion_does_not_global_taint():
    data, _, _ = q2368_two_seat_input()
    data["completions"].append({"generation": True})
    produced = produce(data)
    assert "malformed-completion-record" in rejection_codes(produced)
    lines, _ = evaluate(produced)
    assert sum(line.startswith("HANDOFF") for line in lines) == 2
