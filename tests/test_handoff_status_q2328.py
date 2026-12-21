import json
import subprocess
import sys
from pathlib import Path

import pytest


TOOL = Path(__file__).parents[1] / "tools" / "handoff_status.py"
SNOW = "2026-12-21T10:00:00+00:00"
REPORTED = "2026-12-21T09:59:30+00:00"


def terminal(name, *, address=None, app_state="idle", lifecycle="live", turn=1):
    return {
        "address": address or f"pane-{name}",
        "name": name,
        "state": lifecycle,
        "status": {"state": app_state},
        "turn": turn,
    }


def completion(task="Q-100", worker="dev-cloud1", assignment="a-100", generation=1, turn=1):
    return {
        "state": "confirmed",
        "task_id": task,
        "worker": worker,
        "assignment_id": assignment,
        "generation": generation,
        "turn": turn,
        "reported_at": REPORTED,
        "body": "PRIVATE BODY",
    }


def assignment(**overrides):
    row = {
        "task_id": "Q-100",
        "worker": "dev-cloud1",
        "owner": "dev-sol1",
        "lead": "dev-astra",
        "assignment_id": "a-100",
        "generation": 1,
        "state": "completed",
        "completion": completion(),
        "successor": None,
        "parked": None,
    }
    row.update(overrides)
    return row


def snapshot(rows, terms):
    return {"snapshot_time": SNOW, "terminals": terms, "assignments": rows}


def evaluate(data):
    from tools.handoff_status import evaluate_snapshot

    return evaluate_snapshot(data)


def run_cli(data, tmp_path):
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return subprocess.run([sys.executable, str(TOOL), str(path)], text=True, capture_output=True, check=False)


def test_q2328_terminal_only_known_workers_are_unknown_not_clean_board():
    data = snapshot(
        [],
        [
            terminal("dev-cloud1"),
            terminal("dev-cloud2", app_state="working"),
            terminal("dev-opencode", lifecycle="dead"),
            terminal("dev-lead"),
            terminal("dev-sol1"),
        ],
    )
    assert evaluate(data) == [
        "UNKNOWN worker=dev-cloud1 owner=dev-sol1 reason=missing-current-assignment-evidence",
        "UNKNOWN worker=dev-cloud2 owner=dev-sol2 reason=missing-current-assignment-evidence",
        "UNKNOWN worker=dev-opencode reason=missing-current-assignment-evidence",
    ]


def test_q2328_mixed_present_and_missing_task_rows_and_no_worker_empty_control():
    mixed = evaluate(snapshot([assignment()], [terminal("dev-cloud1"), terminal("dev-cloud2")]))
    assert mixed == [
        "HANDOFF worker=dev-cloud1 owner=dev-sol1 lead=dev-astra completed=Q-100 action=assign next approved queued work or ask owner to select next unit",
        "UNKNOWN worker=dev-cloud2 owner=dev-sol2 reason=missing-current-assignment-evidence",
    ]
    assert evaluate(snapshot([], [])) == ["OK no-actionable-handoffs"]
    assert evaluate(snapshot([], [terminal("dev-lead"), terminal("dev-sol1")])) == ["OK no-actionable-handoffs"]


@pytest.mark.parametrize("bad_state", [[], {}, None, 1, True, "bogus"])
def test_q2328_malformed_assignment_state_is_unknown_not_crash_or_dropped(bad_state):
    row = assignment(state=bad_state)
    lines = evaluate(snapshot([row], [terminal("dev-cloud1")]))
    assert lines == [
        "UNKNOWN worker=dev-cloud1 owner=dev-sol1 lead=dev-astra task=Q-100 reason=malformed-assignment-state"
    ]


def test_q2328_malformed_assignment_state_cli_has_no_traceback(tmp_path):
    result = run_cli(snapshot([assignment(state=[])], [terminal("dev-cloud1")]), tmp_path)
    assert result.returncode == 0
    assert result.stdout == "UNKNOWN worker=dev-cloud1 owner=dev-sol1 lead=dev-astra task=Q-100 reason=malformed-assignment-state\n"
    assert result.stderr == ""
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize("bad_state", [[], {}, None, 1, True])
def test_q2328_malformed_successor_state_is_unknown_not_typeerror(bad_state):
    row = assignment(successor={"task_id": "Q-101", "state": bad_state, "payload": "PRIVATE SUCCESSOR"})
    lines = evaluate(snapshot([row], [terminal("dev-cloud1")]))
    assert lines[0].endswith("reason=invalid-successor-evidence")
    assert "PRIVATE SUCCESSOR" not in lines[0]


def test_q2328_valid_successor_state_controls_remain_distinct():
    for state, prefix in [("queued", "SUCCESSOR"), ("accepted", "SUCCESSOR")]:
        lines = evaluate(snapshot([assignment(successor={"task_id": "Q-101", "state": state})], [terminal("dev-cloud1")]))
        assert lines[0].startswith(prefix + " ")
    for state in ("sent", "unconfirmed"):
        lines = evaluate(snapshot([assignment(successor={"task_id": "Q-101", "state": state})], [terminal("dev-cloud1")]))
        assert lines[0].endswith("reason=successor-transport-unconfirmed-inspect-receipt-recipient-before-retry")


@pytest.mark.parametrize("bad_generation", [True, 1.0, None, [], {}, -1])
def test_q2328_completion_generation_requires_exact_nonnegative_int(bad_generation):
    comp = completion(generation=bad_generation)
    lines = evaluate(snapshot([assignment(completion=comp)], [terminal("dev-cloud1")]))
    assert lines[0].endswith("reason=completion-identity-mismatch")


@pytest.mark.parametrize("bad_turn", [True, 1.0, None, [], {}, -1])
def test_q2328_completion_turn_requires_exact_nonnegative_int(bad_turn):
    comp = completion(turn=bad_turn)
    lines = evaluate(snapshot([assignment(completion=comp)], [terminal("dev-cloud1")]))
    assert lines[0].endswith("reason=completion-turn-mismatch")


@pytest.mark.parametrize("bad_turn", [True, 1.0, None, [], {}, -1])
def test_q2328_terminal_turn_requires_exact_nonnegative_int(bad_turn):
    lines = evaluate(snapshot([assignment()], [terminal("dev-cloud1", turn=bad_turn)]))
    assert lines[0].endswith("reason=completion-turn-mismatch")


def test_q2328_combined_bool_generation_and_turn_do_not_collapose_to_valid_identity():
    comp = completion(generation=True, turn=True)
    lines = evaluate(snapshot([assignment(completion=comp)], [terminal("dev-cloud1", turn=1)]))
    assert lines[0].startswith("UNKNOWN ")
    assert not lines[0].startswith("HANDOFF ")


def test_q2328_valid_integer_generation_and_turn_control_still_handoff():
    lines = evaluate(snapshot([assignment()], [terminal("dev-cloud1", turn=1)]))
    assert lines[0].startswith("HANDOFF worker=dev-cloud1")


def test_q2328_current_parked_evidence_contradicts_completed_handoff():
    row = assignment(parked={"current": True, "kind": "deliberate"})
    lines = evaluate(snapshot([row], [terminal("dev-cloud1")]))
    assert lines[0].endswith("reason=parked-status-contradicted")


def test_q2328_current_parked_evidence_contradicts_active_row():
    row = assignment(state="active", completion=None, parked={"current": True, "kind": "deliberate"})
    lines = evaluate(snapshot([row], [terminal("dev-cloud1", app_state="working")]))
    assert lines[0].endswith("reason=parked-status-contradicted")


@pytest.mark.parametrize("bad_parked", [[], {}, {"current": "yes"}])
def test_q2328_malformed_parked_evidence_on_active_or_completed_is_unknown(bad_parked):
    completed = assignment(parked=bad_parked)
    assert evaluate(snapshot([completed], [terminal("dev-cloud1")]))[0].endswith("reason=malformed-parked-evidence")
    active = assignment(state="active", completion=None, parked=bad_parked)
    assert evaluate(snapshot([active], [terminal("dev-cloud1", app_state="working")]))[0].endswith("reason=malformed-parked-evidence")


def test_q2328_explicit_not_parked_is_benign_and_active_remains_quiet_of_handoff():
    completed = assignment(parked={"current": False})
    assert evaluate(snapshot([completed], [terminal("dev-cloud1")]))[0].startswith("HANDOFF ")
    active = assignment(state="active", completion=None, parked={"current": False})
    lines = evaluate(snapshot([active], [terminal("dev-cloud1", app_state="working")]))
    assert lines == ["ACTIVE worker=dev-cloud1 owner=dev-sol1 lead=dev-astra task=Q-100 reason=current-assignment-active"]
