import copy
import json
import os
import threading

import pytest

from hx.work_record import (
    CorruptRecord,
    GenerationConflict,
    InvalidEvent,
    TerminalRegression,
    WorkRecordStore,
)


AT = "2026-12-20T08:00:00+00:00"


def scope(tmp_path):
    return {
        "team": "dev",
        "repo_root": str(tmp_path / "repo"),
        "task_id": "Q-2206",
        "assignment_generation": 1,
    }


def event(tmp_path, event_id="e1", event_type="brief_intended", **overrides):
    base = {
        "event_id": event_id,
        "type": event_type,
        "at": AT,
        "actor": "dev-lead",
        "record_id": "wr_test",
        "scope": scope(tmp_path),
        "owner": {"name": "dev-sol2", "role": "sol2"},
        "transport_target": {
            "name": "dev-sol2",
            "role": "sol2",
            "address": "w1:p2",
            "session_id": "s1",
        },
        "evidence_refs": {"outbox": "out-1"},
        "payload": {},
    }
    base.update(overrides)
    if event_type == "active_verified" and "actor" not in overrides:
        base["actor"] = "dev-sol2"
    return base


def proof(tmp_path, session="s1", **overrides):
    value = {
        "positive": True,
        "task_id": "Q-2206",
        "session_id": session,
        "provider": "opencode",
        "address": "w1:p2",
        "pid": 123,
        "terminal_created_ms": 456,
        "verified_at": AT,
    }
    value.update(overrides)
    return value


def binding(tmp_path, session="s1", **overrides):
    value = proof(tmp_path, session=session, **overrides)
    value.pop("positive")
    value.pop("task_id")
    return value


def create(store, tmp_path):
    return store.record_event(event(tmp_path))


def test_concurrent_duplicate_event_is_idempotent(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    first = event(tmp_path)
    results = []
    errors = []

    def write():
        try:
            results.append(store.record_event(copy.deepcopy(first), expected_generation=0))
        except Exception as exc:  # pragma: no cover - diagnostic detail on failure
            errors.append(exc)

    threads = [threading.Thread(target=write) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    assert all(not thread.is_alive() for thread in threads)

    assert not errors
    assert len(results) == 8
    assert {item["generation"] for item in results} == {1}
    assert len(list((tmp_path / "records" / "dev").glob("*.json"))) == 1
    assert len(results[0]["transitions"]) == 1


def test_cas_conflict_and_monotonic_generation(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    created = create(store, tmp_path)
    assert created["generation"] == 1

    delivered = event(tmp_path, "e2", "brief_delivered", evidence_refs={"outbox": "out-1"})
    with pytest.raises(GenerationConflict):
        store.record_event(copy.deepcopy(delivered), expected_generation=99)

    changed = store.record_event(delivered, expected_generation=1)
    assert changed["generation"] == 2
    assert [transition["seq"] for transition in changed["transitions"]] == [1, 2]
    assert changed["dispatch_state"] == "delivered"
    assert changed["execution_state"] == "delivered_unverified"


def test_exact_duplicate_after_completion_does_not_increment(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    first = create(store, tmp_path)
    again = store.record_event(event(tmp_path), expected_generation=99)
    assert again == first
    assert again["generation"] == 1


def test_contradictory_same_event_id_is_explicit_conflict(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    conflicting = event(tmp_path)
    conflicting["actor"] = "someone-else"
    changed = store.record_event(conflicting)

    assert changed["generation"] == 2
    assert changed["health_state"] == "conflicting_evidence"
    assert changed["conflicts"][0]["event_id"] == "e1"
    assert changed["execution_state"] == "intended"
    repeat = store.record_event(conflicting)
    assert repeat == changed


def test_corrupt_record_raises_diagnostic_and_is_not_replaced(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    path = tmp_path / "records" / "dev" / "wr_test.json"
    original = path.read_bytes()
    path.write_text("{not json", encoding="utf-8")

    with pytest.raises(CorruptRecord) as excinfo:
        store.get("dev", "wr_test")
    assert "wr_test.json" in str(excinfo.value)
    with pytest.raises(CorruptRecord):
        store.record_event(event(tmp_path, "e2", "brief_delivered"))
    assert path.read_bytes() != original


def test_invalid_incomplete_event_and_scope_escape_rejected(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    incomplete = event(tmp_path)
    del incomplete["scope"]["task_id"]
    with pytest.raises(InvalidEvent):
        store.record_event(incomplete)

    escaped = event(tmp_path)
    escaped["scope"]["team"] = "../dev"
    with pytest.raises(InvalidEvent):
        store.record_event(escaped)

    escaped = event(tmp_path)
    escaped["record_id"] = "../wr_test"
    with pytest.raises(InvalidEvent):
        store.record_event(escaped)

    escaped = event(tmp_path)
    escaped["scope"]["repo_root"] = "../repo"
    with pytest.raises(InvalidEvent):
        store.record_event(escaped)


def test_scope_mismatch_cannot_rewrite_existing_record(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    mismatch = event(tmp_path, "e2", "brief_delivered")
    mismatch["scope"]["task_id"] = "Q-other"
    with pytest.raises(InvalidEvent):
        store.record_event(mismatch)
    assert store.get("dev", "wr_test")["task_id"] == "Q-2206"


def test_refused_and_uncertain_are_not_active(tmp_path):
    refused_store = WorkRecordStore(tmp_path / "refused")
    create(refused_store, tmp_path)
    refused = refused_store.record_event(event(tmp_path, "e2", "brief_refused"))
    assert refused["dispatch_state"] == "refused"
    assert refused["execution_state"] in {"not_started", "intended"}
    assert refused_store.project(refused)["active"] is False

    uncertain_store = WorkRecordStore(tmp_path / "uncertain")
    create(uncertain_store, tmp_path)
    uncertain = uncertain_store.record_event(event(tmp_path, "e2", "delivery_uncertain"))
    assert uncertain["dispatch_state"] == "uncertain"
    assert uncertain["execution_state"] == "active_unknown"
    assert uncertain_store.project(uncertain)["active"] is False


def test_active_requires_exact_positive_task_and_session_evidence(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    store.record_event(event(tmp_path, "e1d", "brief_delivered"))
    active = event(tmp_path, "e2", "active_verified", payload={"proof": proof(tmp_path)})
    changed = store.record_event(active)
    assert changed["execution_state"] == "active_verified"
    assert changed["execution_binding"]["session_id"] == "s1"
    assert changed["binding_generation"] == 1

    wrong_task = event(tmp_path, "e3", "active_verified", payload={"proof": proof(tmp_path, task_id="other")})
    with pytest.raises(InvalidEvent):
        store.record_event(wrong_task)
    negative = event(tmp_path, "e15", "active_verified", payload={"proof": proof(tmp_path, positive=False)})
    with pytest.raises(InvalidEvent):
        store.record_event(negative)


def test_replacement_binding_does_not_inherit_active_proof(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    store.record_event(event(tmp_path, "e1d", "brief_delivered"))
    store.record_event(event(tmp_path, "e2", "active_verified", payload={"proof": proof(tmp_path)}))

    replacement = event(tmp_path, "e3", "binding_replaced", payload={"proof": proof(tmp_path, session="s2")})
    replaced = store.record_event(replacement)
    assert replaced["execution_binding"]["session_id"] == "s2"
    assert replaced["binding_generation"] == 2
    assert replaced["execution_state"] != "active_verified"

    stale = event(tmp_path, "e4", "active_verified", payload={"proof": proof(tmp_path, session="s1")})
    with pytest.raises(InvalidEvent):
        store.record_event(stale)
    fresh = event(tmp_path, "e5", "active_verified", payload={"proof": proof(tmp_path, session="s2")})
    verified = store.record_event(fresh)
    assert verified["execution_state"] == "active_verified"


def test_report_is_not_completion_and_terminal_regression_rejected(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    report = store.record_event(event(
        tmp_path, "e2", "report_accepted", actor="dev-sol2",
        evidence_refs={"report": "r1"}, payload={"task_id": "Q-2206"},
    ))
    assert report["execution_state"] == "reported"
    assert store.project(report)["closed"] is False

    closed = store.record_event(event(
        tmp_path, "e3", "assignment_closed", evidence_refs={"ledger": "rev-7"},
        payload={"task_id": "Q-2206"},
    ))
    assert closed["execution_state"] == "closed"
    assert closed["closed_at"] is not None
    assert store.project(closed)["closed"] is True

    resurrection = event(tmp_path, "e4", "active_verified", payload={"proof": proof(tmp_path)})
    with pytest.raises(TerminalRegression):
        store.record_event(resurrection)
    assert store.get("dev", "wr_test")["execution_state"] == "closed"


def test_crash_safe_write_preserves_last_valid_record(tmp_path, monkeypatch):
    store = WorkRecordStore(tmp_path / "records")
    before = create(store, tmp_path)
    path = tmp_path / "records" / "dev" / "wr_test.json"
    original_bytes = path.read_bytes()

    def fail_replace(src, dst):
        raise OSError("simulated crash")

    monkeypatch.setattr("hx.work_record.os.replace", fail_replace)
    with pytest.raises(OSError):
        store.record_event(event(tmp_path, "e2", "brief_delivered"))
    monkeypatch.undo()

    assert path.read_bytes() == original_bytes
    assert store.get("dev", "wr_test") == before


def test_deterministic_projection_for_same_event_sequence(tmp_path):
    left = WorkRecordStore(tmp_path / "left")
    right = WorkRecordStore(tmp_path / "right")
    events = [
        event(tmp_path),
        event(tmp_path, "e2", "brief_delivered", evidence_refs={"outbox": "out-1"}),
        event(tmp_path, "e3", "active_verified", payload={"proof": proof(tmp_path)}),
        event(tmp_path, "e4", "report_accepted", actor="dev-sol2", evidence_refs={"report": "r1"}, payload={"task_id": "Q-2206"}),
    ]
    for item in events:
        left.record_event(copy.deepcopy(item))
        right.record_event(copy.deepcopy(item))

    left_record = left.get("dev", "wr_test")
    right_record = right.get("dev", "wr_test")
    assert left_record == right_record
    assert left.project(left_record) == right.project(right_record)
    assert json.dumps(left.project(left_record), sort_keys=True) == json.dumps(right.project(right_record), sort_keys=True)


def test_invalid_stored_schema_is_corruption_not_silent_replacement(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    path = tmp_path / "records" / "dev" / "wr_test.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["generation"] = 0
    path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(CorruptRecord):
        store.get("dev", "wr_test")
    with pytest.raises(CorruptRecord):
        store.record_event(event(tmp_path, "e2", "brief_delivered"))


def test_immutable_evidence_reference_conflict_is_rejected(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    conflicting = event(tmp_path, "e2", "brief_delivered", evidence_refs={"outbox": "different"})
    with pytest.raises(InvalidEvent):
        store.record_event(conflicting)
    assert store.get("dev", "wr_test")["evidence"]["outbox"] == "out-1"
    assert store.get("dev", "wr_test")["generation"] == 1


def test_active_proof_cannot_create_a_record(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    active = event(tmp_path, "e1", "active_verified", payload={"proof": proof(tmp_path)})
    with pytest.raises(InvalidEvent):
        store.record_event(active)
    assert store.get("dev", "wr_test") is None



def test_q2213_target_bound_delivery_is_durable_and_replays(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    delivered_event = event(
        tmp_path, "e2", "brief_delivered",
        payload={"binding": binding(tmp_path)},
    )
    delivered = store.record_event(delivered_event)
    assert delivered["dispatch_state"] == "delivered"
    assert delivered["execution_state"] == "delivered_unverified"
    assert delivered["execution_binding"]["session_id"] == "s1"
    assert delivered["binding_generation"] == 1
    assert store.get("dev", "wr_test") == delivered

    verified = store.record_event(event(
        tmp_path, "e3", "active_verified", payload={"proof": proof(tmp_path)},
    ))
    assert verified["execution_state"] == "active_verified"
    assert verified["execution_binding"]["session_id"] == "s1"
    assert store.get("dev", "wr_test") == verified
    assert store.project(store.get("dev", "wr_test"))["active"] is True


def test_q2213_mismatched_delivery_binding_is_refused_without_mutation(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    mismatched = event(
        tmp_path, "e2", "brief_delivered",
        payload={"binding": binding(tmp_path, session="foreign-session", address="t999")},
    )
    with pytest.raises(InvalidEvent):
        store.record_event(mismatched)
    record = store.get("dev", "wr_test")
    assert record["dispatch_state"] == "intended"
    assert record["execution_binding"] is None


@pytest.mark.parametrize(
    "intermediate",
    [None, "brief_held", "brief_queued", "delivery_uncertain", "brief_refused"],
)
def test_q2213_active_proof_requires_positive_delivery(tmp_path, intermediate):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    if intermediate is not None:
        store.record_event(event(tmp_path, "e2", intermediate))
    active = event(tmp_path, "e3", "active_verified", payload={"proof": proof(tmp_path)})
    before = store.get("dev", "wr_test")
    with pytest.raises(InvalidEvent, match="positive durable delivery"):
        store.record_event(active)
    assert store.get("dev", "wr_test") == before
    assert store.project(before)["active"] is False


def test_q2213_replay_rejects_active_transition_without_delivery(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    path = tmp_path / "records" / "dev" / "wr_test.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["transitions"].append({
        "seq": 2,
        "event_id": "e2",
        "type": "active_verified",
        "at": AT,
        "actor": "dev-sol2",
        "owner": data["owner"],
        "transport_target": data["transport_target"],
        "evidence_refs": {},
        "payload": {"proof": proof(tmp_path)},
    })
    data["execution_state"] = "active_verified"
    data["execution_binding"] = binding(tmp_path)
    data["binding_generation"] = 1
    data["generation"] = 2
    data["updated_at"] = AT
    path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(CorruptRecord):
        store.get("dev", "wr_test")
    with pytest.raises(CorruptRecord):
        store.project(data)


def test_q2213_uncertain_cannot_regress_positive_delivery(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    store.record_event(event(tmp_path, "e2", "brief_delivered"))
    before = store.get("dev", "wr_test")
    with pytest.raises(InvalidEvent):
        store.record_event(event(tmp_path, "e3", "delivery_uncertain"))
    assert store.get("dev", "wr_test") == before
    assert before["dispatch_state"] == "delivered"


@pytest.mark.parametrize(
    ("field", "wrong"),
    [
        ("address", "wrong-address"),
        ("session_id", "wrong-session"),
        ("pid", 999),
        ("terminal_created_ms", 999),
    ],
)
def test_q2238_active_proof_rejects_each_binding_dimension(tmp_path, field, wrong):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    exact_binding = binding(tmp_path)
    store.record_event(event(
        tmp_path, "e2", "brief_delivered", payload={"binding": exact_binding},
    ))
    before = store.get("dev", "wr_test")
    wrong_proof = proof(tmp_path, **{field: wrong})
    with pytest.raises(InvalidEvent, match="does not match current binding"):
        store.record_event(event(tmp_path, "e3", "active_verified", payload={"proof": wrong_proof}))
    assert store.get("dev", "wr_test") == before
    assert store.project(before)["active"] is False


def test_q2238_foreign_delivery_binding_fails_specifically_then_exact_binding_replays(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    store.record_event(event(tmp_path, "e2", "brief_delivered"))
    before = store.get("dev", "wr_test")
    foreign = event(
        tmp_path, "e3", "brief_delivered",
        payload={"binding": binding(tmp_path, session="foreign-session")},
    )
    with pytest.raises(InvalidEvent, match="intended transport target"):
        store.record_event(foreign)
    assert store.get("dev", "wr_test") == before

    exact_binding = binding(tmp_path)
    delivered = store.record_event(event(
        tmp_path, "e4", "brief_delivered", payload={"binding": exact_binding},
    ))
    assert delivered["execution_binding"] == exact_binding
    assert store.get("dev", "wr_test")["execution_binding"] == exact_binding
    verified = store.record_event(event(
        tmp_path, "e5", "active_verified", payload={"proof": proof(tmp_path)},
    ))
    assert verified["execution_state"] == "active_verified"
    assert store.project(store.get("dev", "wr_test"))["active"] is True


def test_q2238_invalid_stored_timestamp_fails_closed_and_preserves_bytes(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    valid = store.get("dev", "wr_test")
    assert store.project(valid)["generation"] == 1
    path = tmp_path / "records" / "dev" / "wr_test.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["transitions"][0]["at"] = "not-a-timestamp"
    path.write_text(json.dumps(data), encoding="utf-8")
    corrupt_bytes = path.read_bytes()

    with pytest.raises(CorruptRecord):
        store.get("dev", "wr_test")
    with pytest.raises(CorruptRecord):
        list(store.iter_records("dev"))
    with pytest.raises(CorruptRecord):
        store.project(data)
    with pytest.raises(CorruptRecord):
        store.record_event(event(tmp_path, "e2", "brief_delivered"))
    assert path.read_bytes() == corrupt_bytes


def test_q2238_embedded_cross_team_record_fails_closed_without_touching_valid_records(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    next_generation = event(tmp_path, "e-next", record_id="wr_next")
    next_generation["scope"]["assignment_generation"] = 2
    store.record_event(next_generation)
    other_team = event(tmp_path, "e-other-team", record_id="wr_other")
    other_team["scope"]["team"] = "ops"
    store.record_event(other_team)

    path = tmp_path / "records" / "dev" / "wr_test.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["team"] = "ops"
    path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(CorruptRecord):
        store.get("dev", "wr_test")
    iteration = store.iter_records("dev")
    assert next(iteration)["record_id"] == "wr_next"
    with pytest.raises(CorruptRecord):
        next(iteration)
    assert store.get("dev", "wr_next")["assignment_generation"] == 2
    independent = list(store.iter_records("ops"))
    assert len(independent) == 1
    assert independent[0]["team"] == "ops"


def test_q2238_conflict_latches_across_replay_and_invalid_close_report_do_not_mutate(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    store.record_event(event(tmp_path, "e2", "brief_delivered"))
    active = event(tmp_path, "e3", "active_verified", payload={"proof": proof(tmp_path)})
    store.record_event(active)
    contradictory = copy.deepcopy(active)
    contradictory["type"] = "report_accepted"
    contradictory["payload"] = {"task_id": "Q-other"}
    changed = store.record_event(contradictory)

    reread = store.get("dev", "wr_test")
    assert reread == changed
    assert reread["health_state"] == "conflicting_evidence"
    assert store.project(reread)["active"] is False
    assert store.project(reread)["conflict_count"] == 1

    bad_report = event(
        tmp_path, "e4", "report_accepted", actor="dev-sol2",
        evidence_refs={"report": "r1"}, payload={"task_id": "Q-other"},
    )
    with pytest.raises(InvalidEvent):
        store.record_event(bad_report)
    bad_close = event(
        tmp_path, "e5", "assignment_closed",
        evidence_refs={}, payload={"task_id": "Q-2206"},
    )
    with pytest.raises(InvalidEvent):
        store.record_event(bad_close)
    assert store.get("dev", "wr_test") == reread


def test_q2238_exact_delivery_report_and_terminal_duplicates_remain_idempotent(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    intended = event(tmp_path)
    delivered = event(tmp_path, "e2", "brief_delivered")
    report = event(
        tmp_path, "e3", "report_accepted", actor="dev-sol2",
        evidence_refs={"report": "r1"}, payload={"task_id": "Q-2206"},
    )
    closed = event(
        tmp_path, "e4", "assignment_closed",
        evidence_refs={"ledger": "rev-1"}, payload={"task_id": "Q-2206"},
    )
    store.record_event(intended)
    store.record_event(delivered)
    store.record_event(report)
    final = store.record_event(closed)

    for duplicate in (intended, delivered, report, closed):
        assert store.record_event(copy.deepcopy(duplicate)) == final
    reread = store.get("dev", "wr_test")
    assert reread == final
    assert reread["generation"] == 4
    assert reread["execution_state"] == "closed"
    assert store.project(reread)["active"] is False


@pytest.mark.parametrize(
    ("event_type", "state"),
    [
        ("active_released", "released"),
        ("assignment_failed", "failed"),
        ("assignment_released", "released"),
        ("assignment_cancelled", "cancelled"),
    ],
)
def test_terminal_transitions_close_with_matching_evidence(tmp_path, event_type, state):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    closed = store.record_event(event(
        tmp_path, "e10", event_type, evidence_refs={"ledger": "rev-1"},
        payload={"task_id": "Q-2206"},
    ))
    assert closed["execution_state"] == state
    assert closed["closed_at"] is not None
    assert store.project(closed)["closed"] is True

    with pytest.raises(TerminalRegression):
        store.record_event(event(
            tmp_path, "e11", event_type, evidence_refs={"ledger": "rev-1"},
            payload={"task_id": "Q-2206"},
        ))


def test_held_queued_delivery_and_binding_loss_transitions_remain_consistent(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    held = store.record_event(event(tmp_path, "e12", "brief_held"))
    assert held["dispatch_state"] == "held"
    queued = store.record_event(event(tmp_path, "e13", "brief_queued"))
    assert queued["dispatch_state"] == "queued"
    delivered = store.record_event(event(tmp_path, "e14", "brief_delivered"))
    assert delivered["dispatch_state"] == "delivered"
    active = store.record_event(event(tmp_path, "e4", "active_verified", payload={"proof": proof(tmp_path)}))
    assert active["execution_state"] == "active_verified"
    lost = store.record_event(event(tmp_path, "e16", "binding_lost"))
    assert lost["execution_state"] == "unknown"
    assert store.project(lost)["active"] is False

def test_q2207_refused_delivery_cannot_become_active_and_stale_hold_cannot_regress(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    store.record_event(event(tmp_path, "e2", "brief_refused"))
    active = event(tmp_path, "e3", "active_verified", payload={"proof": proof(tmp_path)})
    with pytest.raises(InvalidEvent):
        store.record_event(active)
    assert store.project(store.get("dev", "wr_test"))["active"] is False

    delivered_store = WorkRecordStore(tmp_path / "delivered")
    create(delivered_store, tmp_path)
    delivered_store.record_event(event(tmp_path, "e2", "brief_delivered"))
    before = delivered_store.get("dev", "wr_test")
    with pytest.raises(InvalidEvent):
        delivered_store.record_event(event(tmp_path, "e3", "brief_held"))
    with pytest.raises(InvalidEvent):
        delivered_store.record_event(event(tmp_path, "e4", "brief_queued"))
    assert delivered_store.get("dev", "wr_test") == before
    assert before["dispatch_state"] == "delivered"


def test_q2207_report_and_close_require_matching_task_evidence(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    bad_report = event(
        tmp_path, "e2", "report_accepted",
        actor="dev-sol2",
        evidence_refs={"report": "r1"},
        payload={"task_id": "Q-other"},
    )
    with pytest.raises(InvalidEvent):
        store.record_event(bad_report)
    no_evidence = event(
        tmp_path, "e3", "report_accepted",
        actor="dev-sol2",
        evidence_refs={},
        payload={"task_id": "Q-2206"},
    )
    with pytest.raises(InvalidEvent):
        store.record_event(no_evidence)
    bad_close = event(
        tmp_path, "e4", "assignment_closed",
        evidence_refs={"ledger": "rev-7"},
        payload={"task_id": "Q-other"},
    )
    with pytest.raises(InvalidEvent):
        store.record_event(bad_close)


def test_q2207_cross_target_proof_cannot_create_foreign_active_binding(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    store.record_event(event(tmp_path, "e2", "brief_delivered"))
    foreign = event(
        tmp_path, "e3", "active_verified",
        payload={"proof": proof(tmp_path, session="foreign-session", address="t999")},
    )
    with pytest.raises(InvalidEvent):
        store.record_event(foreign)
    wrong_actor = event(
        tmp_path, "e4", "active_verified", actor="dev-other",
        payload={"proof": proof(tmp_path)},
    )
    with pytest.raises(InvalidEvent):
        store.record_event(wrong_actor)

    record = store.get("dev", "wr_test")
    assert record["execution_binding"] is None
    assert store.project(record)["active"] is False


def test_q2207_replacement_requires_explicit_evidence_and_separate_active_proof(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    store.record_event(event(tmp_path, "e2", "brief_delivered"))
    replacement = event(
        tmp_path, "e3", "binding_replaced",
        evidence_refs={},
        payload={"proof": proof(tmp_path, session="s2")},
    )
    with pytest.raises(InvalidEvent):
        store.record_event(replacement)

    proven = event(
        tmp_path, "e4", "binding_replaced",
        evidence_refs={"replacement": "reset-1"},
        payload={"proof": proof(tmp_path, session="s2")},
    )
    replaced = store.record_event(proven)
    assert store.project(replaced)["active"] is False
    active = event(
        tmp_path, "e5", "active_verified",
        payload={"proof": proof(tmp_path, session="s2")},
    )
    assert store.record_event(active)["execution_state"] == "active_verified"


def test_q2207_inconsistent_active_projection_is_corruption_and_direct_projection_validates(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    path = tmp_path / "records" / "dev" / "wr_test.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["execution_state"] = "active_verified"
    path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(CorruptRecord):
        store.get("dev", "wr_test")
    with pytest.raises(CorruptRecord):
        store.project(data)


def test_q2207_duplicate_json_keys_and_unknown_transition_are_corruption(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    path = tmp_path / "records" / "dev" / "wr_test.json"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("{", '{"version": 1, "version": 1,', 1), encoding="utf-8")
    with pytest.raises(CorruptRecord):
        store.get("dev", "wr_test")

    second_store = WorkRecordStore(tmp_path / "second")
    create(second_store, tmp_path)
    second_path = tmp_path / "second" / "dev" / "wr_test.json"
    data = json.loads(second_path.read_text(encoding="utf-8"))
    data["transitions"][0]["type"] = "unknown-transition"
    second_path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(CorruptRecord):
        second_store.get("dev", "wr_test")


def test_q2207_cross_team_path_identity_and_symlinks_fail_closed(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    path = tmp_path / "records" / "dev" / "wr_test.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["team"] = "other"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(CorruptRecord):
        store.get("dev", "wr_test")

    with pytest.raises(InvalidEvent):
        WorkRecordStore()

    if hasattr(os, "symlink"):
        real_root = tmp_path / "real-root"
        real_root.mkdir()
        root_link = tmp_path / "root-link"
        try:
            os.symlink(real_root, root_link, target_is_directory=True)
        except (OSError, NotImplementedError):
            pass
        else:
            with pytest.raises(InvalidEvent):
                WorkRecordStore(root_link)

        team_root = tmp_path / "team-root"
        outside = tmp_path / "outside"
        outside.mkdir()
        team_root.mkdir()
        try:
            os.symlink(outside, team_root / "dev", target_is_directory=True)
        except (OSError, NotImplementedError):
            pass
        else:
            symlinked = WorkRecordStore(team_root)
            with pytest.raises((InvalidEvent, CorruptRecord)):
                symlinked.get("dev", "wr_test")

        record_root = tmp_path / "record-link-root"
        linked_store = WorkRecordStore(record_root)
        create(linked_store, tmp_path)
        record_path = record_root / "dev" / "wr_test.json"
        outside_record = tmp_path / "outside-record.json"
        outside_record.write_bytes(record_path.read_bytes())
        try:
            record_path.unlink()
            os.symlink(outside_record, record_path)
        except (OSError, NotImplementedError):
            pass
        else:
            with pytest.raises(CorruptRecord):
                linked_store.get("dev", "wr_test")


def test_q2207_duplicate_assignment_scope_is_rejected_and_new_generation_allowed(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    duplicate = event(tmp_path, "e-other", record_id="wr_other")
    with pytest.raises(InvalidEvent):
        store.record_event(duplicate)

    next_generation = event(tmp_path, "e-next", record_id="wr_next")
    next_generation["scope"]["assignment_generation"] = 2
    assert store.record_event(next_generation)["assignment_generation"] == 2


def test_q2207_concurrent_distinct_ids_cannot_create_duplicate_assignment(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    events = [
        event(tmp_path, "e1", record_id="wr_one"),
        event(tmp_path, "e2", record_id="wr_two"),
    ]
    results = []
    errors = []

    def write(item):
        try:
            results.append(store.record_event(copy.deepcopy(item)))
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(item,)) for item in events]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    assert all(not thread.is_alive() for thread in threads)

    assert len(results) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], InvalidEvent)
    stored = list(store.iter_records("dev"))
    assert len(stored) == 1
    assert stored[0]["generation"] == 1
    assert len(list((tmp_path / "records" / "dev").glob("*.json"))) == 1

    winner_id = results[0]["record_id"]
    loser = next(item for item in events if item["record_id"] != winner_id)
    with pytest.raises(InvalidEvent):
        store.record_event(copy.deepcopy(loser))
    assert len(list(store.iter_records("dev"))) == 1

    separate_team = event(tmp_path, "e-other-team", record_id="wr_other_team")
    separate_team["scope"]["team"] = "ops"
    assert store.record_event(separate_team)["team"] == "ops"
    assert len(list(store.iter_records("dev"))) == 1
    assert len(list(store.iter_records("ops"))) == 1


def test_q2207_conflicting_evidence_cannot_project_verified_active(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    store.record_event(event(tmp_path, "e2", "brief_delivered"))
    active = event(tmp_path, "e3", "active_verified", payload={"proof": proof(tmp_path)})
    store.record_event(active)

    contradictory = copy.deepcopy(active)
    contradictory["type"] = "report_accepted"
    contradictory["payload"] = {"task_id": "Q-other"}
    changed = store.record_event(contradictory)
    assert changed["health_state"] == "conflicting_evidence"
    assert changed["execution_state"] != "active_verified"
    assert store.project(changed)["active"] is False
    assert changed["conflicts"]
    with pytest.raises(InvalidEvent):
        store.record_event(event(tmp_path, "e4", "active_verified", payload={"proof": proof(tmp_path)}))
