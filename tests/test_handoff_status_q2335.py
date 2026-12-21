import json
import subprocess
import sys
from pathlib import Path


TOOL = Path(__file__).parents[1] / "tools" / "handoff_status.py"
SNOW = "2026-12-21T10:00:00+00:00"
REPORTED = "2026-12-21T09:59:30+00:00"


def terminal(name, address, *, turn=1, state="live", app_state="idle"):
    return {
        "address": address,
        "name": name,
        "state": state,
        "status": {"state": app_state},
        "turn": turn,
    }


def completion(task, worker, assignment, generation=1, turn=1):
    return {
        "state": "confirmed",
        "task_id": task,
        "worker": worker,
        "assignment_id": assignment,
        "generation": generation,
        "turn": turn,
        "reported_at": REPORTED,
    }


def assignment(worker="dev-cloud1", owner="dev-sol1", *, task="Q-100", assignment_id="a-100", generation=1, comp_worker=None, state="completed", successor=None, parked=None):
    return {
        "task_id": task,
        "worker": worker,
        "owner": owner,
        "lead": "dev-astra",
        "assignment_id": assignment_id,
        "generation": generation,
        "state": state,
        "completion": completion(task, comp_worker or worker, assignment_id, generation) if state == "completed" else None,
        "successor": successor,
        "parked": parked,
    }


def snapshot(rows, terms):
    return {"snapshot_time": SNOW, "terminals": terms, "assignments": rows}


def evaluate(data):
    from tools.handoff_status import evaluate_snapshot

    return evaluate_snapshot(data)


def run_cli(data, tmp_path):
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return subprocess.run([sys.executable, str(TOOL), str(path)], text=True, capture_output=True, check=False)


def test_q2335_address_alias_cannot_bypass_cloud1_wrong_owner(tmp_path):
    row = assignment("pane-1", "dev-sol2", comp_worker="pane-1")
    result = run_cli(snapshot([row], [terminal("dev-cloud1", "pane-1")]), tmp_path)
    assert result.returncode == 0
    assert result.stdout == "UNKNOWN worker=dev-cloud1 owner=dev-sol2 lead=dev-astra task=Q-100 reason=ownership-mismatch\n"
    assert not result.stdout.startswith("HANDOFF")


def test_q2335_address_alias_with_correct_owner_normalizes_to_canonical_name():
    row = assignment("pane-1", "dev-sol1", comp_worker="pane-1")
    lines = evaluate(snapshot([row], [terminal("dev-cloud1", "pane-1")]))
    assert lines == [
        "HANDOFF worker=dev-cloud1 owner=dev-sol1 lead=dev-astra completed=Q-100 action=assign next approved queued work or ask owner to select next unit"
    ]


def test_q2335_named_and_aliased_conflicting_rows_same_terminal_are_one_unknown(tmp_path):
    named = assignment("dev-cloud1", "dev-sol1")
    aliased = assignment("pane-1", "dev-sol2", comp_worker="pane-1")
    result = run_cli(snapshot([named, aliased], [terminal("dev-cloud1", "pane-1")]), tmp_path)
    assert result.returncode == 0
    assert result.stdout == "UNKNOWN worker=dev-cloud1 task=Q-100 reason=conflicting-current-records\n"
    assert "HANDOFF" not in result.stdout


def test_q2335_semantically_equivalent_name_and_address_rows_dedupe_to_one_action():
    named = assignment("dev-cloud1", "dev-sol1")
    aliased = assignment("pane-1", "dev-sol1", comp_worker="pane-1")
    lines = evaluate(snapshot([named, aliased], [terminal("dev-cloud1", "pane-1")]))
    assert lines == [
        "HANDOFF worker=dev-cloud1 owner=dev-sol1 lead=dev-astra completed=Q-100 action=assign next approved queued work or ask owner to select next unit"
    ]


def test_q2335_conflicting_generation_or_evidence_aliases_do_not_dedupe():
    named = assignment("dev-cloud1", "dev-sol1")
    aliased = assignment("pane-1", "dev-sol1", generation=2, comp_worker="pane-1")
    lines = evaluate(snapshot([named, aliased], [terminal("dev-cloud1", "pane-1")]))
    assert lines == ["UNKNOWN worker=dev-cloud1 task=Q-100 reason=conflicting-current-records"]


def test_q2335_duplicate_name_with_different_addresses_is_ambiguous():
    terms = [terminal("dev-cloud1", "pane-1"), terminal("dev-cloud1", "pane-2")]
    lines = evaluate(snapshot([assignment()], terms))
    assert lines[0].startswith("UNKNOWN ")
    assert lines[0].endswith("reason=ambiguous-terminal-rows")
    assert not lines[0].startswith("HANDOFF")


def test_q2335_duplicate_address_with_different_names_is_ambiguous():
    terms = [terminal("dev-cloud1", "pane-1"), terminal("dev-cloud2", "pane-1")]
    lines = evaluate(snapshot([assignment()], terms))
    assert lines[0].startswith("UNKNOWN ")
    assert lines[0].endswith("reason=ambiguous-terminal-rows")


def test_q2335_swapped_name_address_aliases_are_ambiguous_not_first_match():
    terms = [terminal("dev-cloud1", "pane-1"), terminal("pane-1", "dev-cloud1")]
    lines = evaluate(snapshot([assignment()], terms))
    assert lines[0].startswith("UNKNOWN ")
    assert lines[0].endswith("reason=ambiguous-terminal-rows")


def test_q2335_name_address_overlap_chain_is_ambiguous():
    terms = [terminal("dev-cloud1", "shared"), terminal("other-worker", "dev-cloud1")]
    lines = evaluate(snapshot([assignment()], terms))
    assert lines[0].startswith("UNKNOWN ")
    assert lines[0].endswith("reason=ambiguous-terminal-rows")


def test_q2335_wrong_completion_identity_on_other_terminal_remains_unknown():
    row = assignment(comp_worker="dev-cloud2")
    terms = [terminal("dev-cloud1", "pane-1"), terminal("dev-cloud2", "pane-2")]
    lines = evaluate(snapshot([row], terms))
    assert lines[0].endswith("reason=completion-identity-mismatch")


def test_q2335_independent_terminal_remains_visible_alongside_conflict():
    good = assignment("dev-cloud1", "dev-sol1")
    named = assignment("dev-cloud2", "dev-sol2", task="Q-200", assignment_id="a-200")
    aliased = assignment("pane-2", "dev-sol1", task="Q-200", assignment_id="a-200", comp_worker="pane-2")
    terms = [terminal("dev-cloud1", "pane-1"), terminal("dev-cloud2", "pane-2")]
    lines = evaluate(snapshot([good, named, aliased], terms))
    assert lines == [
        "HANDOFF worker=dev-cloud1 owner=dev-sol1 lead=dev-astra completed=Q-100 action=assign next approved queued work or ask owner to select next unit",
        "UNKNOWN worker=dev-cloud2 task=Q-200 reason=conflicting-current-records",
    ]


def test_q2335_two_independent_all_idle_owner_handoffs_keep_canonical_workers():
    rows = [
        assignment("dev-cloud1", "dev-sol1"),
        assignment("dev-cloud2", "dev-sol2", task="Q-200", assignment_id="a-200"),
    ]
    terms = [terminal("dev-cloud1", "pane-1"), terminal("dev-cloud2", "pane-2")]
    lines = evaluate(snapshot(rows, terms))
    assert [line.split()[1] for line in lines] == ["worker=dev-cloud1", "worker=dev-cloud2"]
    assert all(line.startswith("HANDOFF ") for line in lines)


def test_q2335_missing_assignment_alias_enumeration_uses_canonical_identity():
    lines = evaluate(snapshot([], [terminal("dev-cloud1", "pane-1")]))
    assert lines == ["UNKNOWN worker=dev-cloud1 owner=dev-sol1 reason=missing-current-assignment-evidence"]


def test_q2335_active_and_parked_alias_rows_do_not_emit_handoff():
    active = assignment("pane-1", "dev-sol1", state="active")
    parked = assignment(
        "dev-opencode",
        None,
        task="none",
        state="parked",
        parked={"current": True, "kind": "unclaimed-resource"},
    )
    terms = [terminal("dev-cloud1", "pane-1", app_state="working"), terminal("dev-opencode", "pane-op")]
    lines = evaluate(snapshot([active, parked], terms))
    assert lines == [
        "ACTIVE worker=dev-cloud1 owner=dev-sol1 lead=dev-astra task=Q-100 reason=current-assignment-active",
        "PARKED worker=dev-opencode reason=deliberately-parked-no-action",
    ]
    assert not any(line.startswith("HANDOFF ") for line in lines)


def test_q2335_unrelated_lead_or_unknown_terminal_role_gets_no_handoff():
    for worker, address in [("dev-lead", "pane-lead"), ("misc-pane", "pane-misc")]:
        row = assignment(worker, "dev-sol1", comp_worker=worker)
        lines = evaluate(snapshot([row], [terminal(worker, address)]))
        assert lines[0].startswith("UNKNOWN ")
        assert lines[0].endswith("reason=unsupported-worker-role")
        assert not lines[0].startswith("HANDOFF ")
