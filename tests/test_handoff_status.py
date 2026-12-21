import json
import subprocess
import sys
from pathlib import Path

import pytest


TOOL = Path(__file__).parents[1] / "tools" / "handoff_status.py"
SNOW = "2026-12-21T10:00:00+00:00"
REPORTED = "2026-12-21T09:59:30+00:00"


def terminal(name, *, address=None, app_state="idle", lifecycle="live", turn=7, parent=None):
    value = {
        "address": address or f"pane-{name}",
        "name": name,
        "state": lifecycle,
        "status": {"app": name.removeprefix("dev-"), "state": app_state},
        "turn": turn,
    }
    if parent is not None:
        value["parent"] = {"name": parent}
    return value


def completion(task="Q-100", worker="dev-cloud1", assignment="a-100", generation=2, turn=7, reported=REPORTED, state="confirmed"):
    return {
        "state": state,
        "task_id": task,
        "worker": worker,
        "assignment_id": assignment,
        "generation": generation,
        "turn": turn,
        "reported_at": reported,
        "body": "PRIVATE REPORT BODY",
    }


_MISSING = object()


def assignment(
    task="Q-100",
    worker="dev-cloud1",
    owner="dev-sol1",
    *,
    lead="dev-astra",
    state="completed",
    assignment_id="a-100",
    generation=2,
    comp=_MISSING,
    successor=None,
    parked=None,
    claimed=None,
):
    if comp is _MISSING and state == "completed":
        comp = completion(task, worker, assignment_id, generation)
    if comp is _MISSING:
        comp = None
    row = {
        "task_id": task,
        "worker": worker,
        "owner": owner,
        "lead": lead,
        "assignment_id": assignment_id,
        "generation": generation,
        "state": state,
        "completion": comp,
        "successor": successor,
        "parked": parked,
    }
    if claimed is not None:
        row["claimed"] = claimed
    return row


def snapshot(rows, terms):
    return {"snapshot_time": SNOW, "terminals": terms, "assignments": rows}


def evaluate(data, *args, **kwargs):
    from tools.handoff_status import evaluate_snapshot

    return evaluate_snapshot(data, *args, **kwargs)


def run_cli(data=None, *, args=(), tmp_path=None, text=None):
    target = tmp_path / "snapshot.json"
    if text is None:
        text = json.dumps(data)
    target.write_text(text, encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(TOOL), str(target), *args],
        text=True,
        capture_output=True,
        check=False,
    )


def test_all_finished_no_successors_names_workers_owners_and_actions():
    data = snapshot(
        [
            assignment("Q-100", "dev-cloud1", "dev-sol1"),
            assignment("Q-200", "dev-cloud2", "dev-sol2", assignment_id="a-200", generation=4),
        ],
        [terminal("dev-cloud1", parent="dev-lead"), terminal("dev-cloud2", parent="dev-lead")],
    )
    assert evaluate(data) == [
        "HANDOFF worker=dev-cloud1 owner=dev-sol1 lead=dev-astra completed=Q-100 action=assign next approved queued work or ask owner to select next unit",
        "HANDOFF worker=dev-cloud2 owner=dev-sol2 lead=dev-astra completed=Q-200 action=assign next approved queued work or ask owner to select next unit",
    ]


def test_healthy_active_assignment_is_not_a_handoff():
    row = assignment(state="active", comp=None)
    data = snapshot([row], [terminal("dev-cloud1", app_state="working")])
    assert evaluate(data) == [
        "ACTIVE worker=dev-cloud1 owner=dev-sol1 lead=dev-astra task=Q-100 reason=current-assignment-active"
    ]


def test_missing_completion_evidence_is_unknown_not_finished():
    row = assignment(comp=None)
    data = snapshot([row], [terminal("dev-cloud1")])
    lines = evaluate(data)
    assert lines == ["UNKNOWN worker=dev-cloud1 owner=dev-sol1 lead=dev-astra task=Q-100 reason=missing-completion-evidence"]


@pytest.mark.parametrize("state", ["sent", "staged", "pending", "uncertain", "unconfirmed"])
def test_transport_state_is_not_confirmed_pickup_and_requires_receipt_inspection(state):
    row = assignment(successor={"task_id": "Q-101", "state": state, "payload": "PRIVATE MESSAGE"})
    lines = evaluate(snapshot([row], [terminal("dev-cloud1")]))
    assert lines == [
        "UNKNOWN worker=dev-cloud1 owner=dev-sol1 lead=dev-astra task=Q-100 reason=successor-transport-unconfirmed-inspect-receipt-recipient-before-retry"
    ]
    assert "PRIVATE MESSAGE" not in lines[0]


def test_queued_successor_is_named_for_owner_dispatch_and_accepted_is_not_unassigned():
    queued = assignment(successor={"task_id": "Q-101", "state": "queued"})
    accepted = assignment(successor={"task_id": "Q-101", "state": "accepted"})
    terms = [terminal("dev-cloud1")]
    assert evaluate(snapshot([queued], terms)) == [
        "SUCCESSOR worker=dev-cloud1 owner=dev-sol1 lead=dev-astra completed=Q-100 successor=Q-101 state=queued action=owner confirm and dispatch through the established tool"
    ]
    assert evaluate(snapshot([accepted], terms)) == [
        "SUCCESSOR worker=dev-cloud1 owner=dev-sol1 lead=dev-astra completed=Q-100 successor=Q-101 state=accepted action=await pickup or current work; do not treat as unassigned"
    ]


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"task_id": "Q-999"}, "completion-identity-mismatch"),
        ({"worker": "dev-cloud2"}, "completion-identity-mismatch"),
        ({"assignment_id": "old"}, "completion-identity-mismatch"),
        ({"generation": 1}, "completion-identity-mismatch"),
        ({"turn": 6}, "completion-turn-mismatch"),
        ({"reported_at": "2026-12-21T08:00:00+00:00"}, "completion-stale"),
        ({"state": "unconfirmed"}, "completion-unconfirmed"),
    ],
)
def test_stale_mismatched_or_unconfirmed_completion_is_unknown(change, reason):
    comp = completion()
    comp.update(change)
    row = assignment(comp=comp)
    lines = evaluate(snapshot([row], [terminal("dev-cloud1")]), stale_seconds=3600)
    assert lines == [f"UNKNOWN worker=dev-cloud1 owner=dev-sol1 lead=dev-astra task=Q-100 reason={reason}"]


def test_intentionally_idle_unclaimed_opencode_is_parked_without_action():
    row = assignment(
        task="none",
        worker="dev-opencode",
        owner=None,
        lead=None,
        state="parked",
        comp=None,
        parked={"current": True, "kind": "unclaimed-resource"},
    )
    lines = evaluate(snapshot([row], [terminal("dev-opencode")]))
    assert lines == ["PARKED worker=dev-opencode reason=deliberately-parked-no-action"]


def test_parked_status_does_not_override_contradictory_active_evidence():
    parked = assignment(
        task="none",
        worker="dev-opencode",
        owner=None,
        lead=None,
        state="parked",
        comp=None,
        parked={"current": True, "kind": "unclaimed-resource"},
    )
    active = assignment(
        task="Q-300",
        worker="dev-opencode",
        owner="dev-sol1",
        state="active",
        comp=None,
        claimed=True,
    )
    lines = evaluate(snapshot([parked, active], [terminal("dev-opencode")]))
    assert lines == ["UNKNOWN worker=dev-opencode task=Q-300+none reason=conflicting-current-records"]


def test_opencode_completed_work_requires_explicit_current_claim():
    row = assignment(worker="dev-opencode", owner="dev-sol1", comp=completion(worker="dev-opencode"), claimed=False)
    lines = evaluate(snapshot([row], [terminal("dev-opencode")]))
    assert lines == ["UNKNOWN worker=dev-opencode owner=dev-sol1 lead=dev-astra task=Q-100 reason=missing-current-claim"]


def test_missing_dead_or_unknown_pane_is_not_inferred_idle():
    row = assignment()
    assert evaluate(snapshot([row], []))[0].endswith("reason=missing-terminal")
    assert evaluate(snapshot([row], [terminal("dev-cloud1", lifecycle="dead")]))[0].endswith("reason=terminal-state-unknown")
    assert evaluate(snapshot([row], [terminal("dev-cloud1", app_state="mystery")]))[0].endswith("reason=terminal-state-unknown")


def test_idle_pane_with_active_assignment_is_contradictory_not_handoff():
    row = assignment(state="active", comp=None)
    lines = evaluate(snapshot([row], [terminal("dev-cloud1")]))
    assert lines[0].endswith("reason=active-assignment-but-pane-not-working")


def test_exact_duplicate_rows_dedupe_but_conflicting_rows_reconcile():
    row = assignment()
    exact = evaluate(snapshot([row, dict(row)], [terminal("dev-cloud1")]))
    assert exact[0].startswith("HANDOFF ")
    other = assignment(task="Q-101", assignment_id="a-101")
    lines = evaluate(snapshot([row, other], [terminal("dev-cloud1")]))
    assert lines == ["UNKNOWN worker=dev-cloud1 task=Q-100+Q-101 reason=conflicting-current-records"]


def test_cloud_ownership_is_enforced():
    row = assignment(worker="dev-cloud1", owner="dev-sol2", comp=completion(worker="dev-cloud1"))
    lines = evaluate(snapshot([row], [terminal("dev-cloud1")]))
    assert lines == ["UNKNOWN worker=dev-cloud1 owner=dev-sol2 lead=dev-astra task=Q-100 reason=ownership-mismatch"]


def test_privacy_controls_do_not_emit_report_or_message_payloads():
    comp = completion()
    comp["body"] = "SECRET-REPORT-BODY"
    row = assignment(comp=comp, successor={"task_id": "Q-101", "state": "queued", "payload": "SECRET-PAYLOAD"})
    lines = evaluate(snapshot([row], [terminal("dev-cloud1")]))
    output = "\n".join(lines)
    assert "SECRET-REPORT-BODY" not in output
    assert "SECRET-PAYLOAD" not in output


def test_cli_normal_entrypoint_plain_deterministic_output_and_no_writes(tmp_path):
    data = snapshot([assignment()], [terminal("dev-cloud1")])
    first = run_cli(data, tmp_path=tmp_path)
    second = run_cli(data, tmp_path=tmp_path)
    assert first.returncode == 0, first.stderr
    assert first.stdout == second.stdout
    assert first.stderr == ""
    assert first.stdout == "HANDOFF worker=dev-cloud1 owner=dev-sol1 lead=dev-astra completed=Q-100 action=assign next approved queued work or ask owner to select next unit\n"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["snapshot.json"]


def test_cli_help_documents_offline_contract():
    result = subprocess.run([sys.executable, str(TOOL), "--help"], text=True, capture_output=True, check=False)
    assert result.returncode == 0
    assert "offline" in result.stdout
    assert "snapshot_time" in result.stdout
    assert "assignments" in result.stdout
    assert "no dispatch" in result.stdout


@pytest.mark.parametrize("text", ["not json", json.dumps([]), json.dumps({"snapshot_time": SNOW})])
def test_cli_invalid_input_controlled_nonzero_without_traceback(tmp_path, text):
    result = run_cli(tmp_path=tmp_path, text=text)
    assert result.returncode != 0
    assert result.stderr.startswith("error: ")
    assert "Traceback" not in result.stderr
    assert result.stdout == ""


def test_cli_structurally_malformed_assignment_controlled_nonzero(tmp_path):
    data = snapshot([{"worker": "dev-cloud1"}], [terminal("dev-cloud1")])
    result = run_cli(data, tmp_path=tmp_path)
    assert result.returncode != 0
    assert result.stderr.startswith("error: ")
    assert "Traceback" not in result.stderr


def test_malformed_successor_evidence_is_unknown_not_handoff():
    row = assignment(successor={"state": "queued"})
    lines = evaluate(snapshot([row], [terminal("dev-cloud1")]))
    assert lines[0].endswith("reason=invalid-successor-evidence")


def test_conflicting_terminal_rows_are_ambiguous_not_idle():
    first = terminal("dev-cloud1", turn=7)
    second = terminal("dev-cloud1", turn=8)
    lines = evaluate(snapshot([assignment()], [first, second]))
    assert lines[0].endswith("reason=ambiguous-terminal-rows")


def test_confirmed_completion_contradicting_active_assignment_is_unknown():
    row = assignment(state="active", comp=completion())
    lines = evaluate(snapshot([row], [terminal("dev-cloud1", app_state="working")]))
    assert lines[0].endswith("reason=contradictory-active-completion-evidence")


def test_future_completion_report_is_stale_not_current():
    comp = completion(reported="2026-12-21T10:00:01+00:00")
    lines = evaluate(snapshot([assignment(comp=comp)], [terminal("dev-cloud1")]))
    assert lines[0].endswith("reason=completion-stale")



def test_malformed_completion_and_successor_values_are_unknown_not_crashes():
    row = assignment(comp=[])
    lines = evaluate(snapshot([row], [terminal("dev-cloud1")]))
    assert lines[0].endswith("reason=malformed-completion-evidence")
    row = assignment(successor=[])
    lines = evaluate(snapshot([row], [terminal("dev-cloud1")]))
    assert lines[0].endswith("reason=invalid-successor-evidence")
