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


T0 = "2026-12-20T08:00:00+00:00"
T1 = "2026-12-20T08:01:00+00:00"
T2 = "2026-12-20T08:02:00+00:00"
T3 = "2026-12-20T08:03:00+00:00"
T4 = "2026-12-20T08:04:00+00:00"
T5 = "2026-12-20T08:05:00+00:00"
T6 = "2026-12-20T08:06:00+00:00"
T9 = "2026-12-20T08:09:00+00:00"
T10 = "2026-12-20T08:10:00+00:00"


def scoped_event(tmp_path, record_id="wr_test", generation=1, repo_name="repo", **kwargs):
    item = event(tmp_path, **kwargs)
    item["record_id"] = record_id
    item["scope"]["assignment_generation"] = generation
    item["scope"]["repo_root"] = str(tmp_path / repo_name)
    return item


def deliver_with_binding(store, tmp_path, *, record_id="wr_test", generation=1,
                         repo_name="repo", event_id="e2", session="s1", verified_at=T1):
    return store.record_event(scoped_event(
        tmp_path, record_id, generation, repo_name,
        event_id=event_id, event_type="brief_delivered", at=T1,
        payload={"binding": binding(tmp_path, session=session, verified_at=verified_at)},
    ))


def prove_active(store, tmp_path, *, record_id="wr_test", generation=1,
                 repo_name="repo", event_id="e3", session="s1", verified_at=T2, at=T3):
    return store.record_event(scoped_event(
        tmp_path, record_id, generation, repo_name,
        event_id=event_id, event_type="active_verified", at=at,
        payload={"proof": proof(tmp_path, session=session, verified_at=verified_at)},
    ))


def create_active_record(store, tmp_path, *, record_id="wr_test", generation=1, repo_name="repo"):
    store.record_event(scoped_event(tmp_path, record_id, generation, repo_name, event_id="e1", at=T0))
    deliver_with_binding(store, tmp_path, record_id=record_id, generation=generation, repo_name=repo_name)
    return prove_active(store, tmp_path, record_id=record_id, generation=generation, repo_name=repo_name)


def public_projection_keys():
    return {
        "record_id", "team", "repo_root", "task_id", "assignment_generation",
        "owner", "transport_target", "dispatch_state", "execution_state", "health_state",
        "active", "closed", "binding_generation", "session_id", "generation", "updated_at",
        "conflict_count",
    }


def internal_projection_keys():
    return public_projection_keys() | {
        "current_binding", "current_binding_verified_at", "active_proof",
    }


def assert_internal_shape(details):
    assert set(details) == internal_projection_keys()
    if details["current_binding"] is not None:
        assert set(details["current_binding"]) == {
            "provider", "address", "pid", "terminal_created_ms", "session_id",
        }
    if details["active_proof"] is not None:
        assert set(details["active_proof"]) == {"event_id", "seq", "verified_at"}


def test_q2244_public_project_shape_remains_exact_and_internal_shape_is_explicit(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    record = create_active_record(store, tmp_path)

    public = store.project(record)
    assert set(public) == public_projection_keys()
    assert "current_binding" not in public
    assert "active_proof" not in public

    details = store.internal_projection(record)
    assert_internal_shape(details)
    for key in public_projection_keys():
        assert details[key] == public[key]
    assert store.internal_projection(store.get("dev", "wr_test")) == details


def test_q2244_internal_projection_separates_binding_delivery_and_active_proof_times(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    record = create_active_record(store, tmp_path)
    assert record["execution_binding"]["verified_at"] == T1
    assert record["updated_at"] == T3

    details = store.internal_projection(record)
    assert details["current_binding"] == {
        "provider": "opencode",
        "address": "w1:p2",
        "pid": 123,
        "terminal_created_ms": 456,
        "session_id": "s1",
    }
    assert details["current_binding_verified_at"] == T1
    assert details["active_proof"] == {"event_id": "e3", "seq": 3, "verified_at": T2}
    assert details["active_proof"]["verified_at"] not in {T1, T3, record["updated_at"]}


def test_q2244_repeated_active_proof_uses_latest_transition_sequence_not_max_wallclock(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create_active_record(store, tmp_path)
    record = prove_active(store, tmp_path, event_id="e4", verified_at=T1, at=T4)

    details = store.internal_projection(record)
    assert details["active_proof"] == {"event_id": "e4", "seq": 4, "verified_at": T1}


def test_q2244_same_tuple_replacement_updates_binding_time_without_rewriting_active_proof(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create_active_record(store, tmp_path)
    replacement = proof(tmp_path, session="s1", verified_at=T9)
    record = store.record_event(scoped_event(
        tmp_path,
        event_id="e4", event_type="binding_replaced", at=T10,
        evidence_refs={"replacement": "same-tuple"},
        payload={"proof": replacement},
    ))

    details = store.internal_projection(record)
    assert record["binding_generation"] == 1
    assert details["current_binding_verified_at"] == T9
    assert details["active_proof"] == {"event_id": "e3", "seq": 3, "verified_at": T2}


def test_q2244_changed_replacement_invalidates_proof_until_matching_active_transition(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create_active_record(store, tmp_path)
    replaced = store.record_event(scoped_event(
        tmp_path,
        event_id="e4", event_type="binding_replaced", at=T4,
        evidence_refs={"replacement": "reset-1"},
        payload={"proof": proof(tmp_path, session="s2", verified_at=T4)},
    ))

    replaced_details = store.internal_projection(replaced)
    assert replaced_details["binding_generation"] == 2
    assert replaced_details["current_binding"]["session_id"] == "s2"
    assert replaced_details["current_binding_verified_at"] == T4
    assert replaced_details["execution_state"] == "delivered_unverified"
    assert replaced_details["active_proof"] is None

    proof2 = prove_active(store, tmp_path, event_id="e5", session="s2", verified_at=T6, at=T6)
    details = store.internal_projection(proof2)
    assert details["active"] is True
    assert details["active_proof"] == {"event_id": "e5", "seq": 5, "verified_at": T6}


def test_q2244_no_active_proof_for_intended_or_delivery_only_records(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    intended = create(store, tmp_path)
    intended_details = store.internal_projection(intended)
    assert intended_details["current_binding"] is None
    assert intended_details["current_binding_verified_at"] is None
    assert intended_details["active_proof"] is None

    delivered = deliver_with_binding(store, tmp_path)
    delivered_details = store.internal_projection(delivered)
    assert delivered_details["current_binding"] is not None
    assert delivered_details["current_binding_verified_at"] == T1
    assert delivered_details["execution_state"] == "delivered_unverified"
    assert delivered_details["active_proof"] is None


def close_event_for(tmp_path, record_id, generation, event_id="e9", event_type="assignment_closed"):
    return scoped_event(
        tmp_path, record_id, generation,
        event_id=event_id, event_type=event_type, at=T9,
        evidence_refs={"ledger": "rev-1"}, payload={"task_id": "Q-2206"},
    )


def test_q2244_conflict_loss_report_and_terminal_states_have_no_current_active_proof(tmp_path):
    store = WorkRecordStore(tmp_path / "records")

    create_active_record(store, tmp_path, record_id="wr_conflict", generation=1)
    conflicting = scoped_event(
        tmp_path, "wr_conflict", 1,
        event_id="e3", event_type="report_accepted", actor="dev-sol2",
        evidence_refs={"report": "other"}, payload={"task_id": "Q-other"},
    )
    conflicted = store.record_event(conflicting)
    assert conflicted["health_state"] == "conflicting_evidence"
    assert store.internal_projection(conflicted)["active_proof"] is None

    store.record_event(scoped_event(tmp_path, "wr_lost", 2, event_id="e1"))
    deliver_with_binding(store, tmp_path, record_id="wr_lost", generation=2)
    prove_active(store, tmp_path, record_id="wr_lost", generation=2)
    lost = store.record_event(scoped_event(
        tmp_path, "wr_lost", 2, event_id="e4", event_type="binding_lost", at=T4,
    ))
    assert lost["execution_state"] == "unknown"
    assert store.internal_projection(lost)["active_proof"] is None

    store.record_event(scoped_event(tmp_path, "wr_report", 3, event_id="e1"))
    deliver_with_binding(store, tmp_path, record_id="wr_report", generation=3)
    prove_active(store, tmp_path, record_id="wr_report", generation=3)
    reported = store.record_event(scoped_event(
        tmp_path, "wr_report", 3,
        event_id="e4", event_type="report_accepted", actor="dev-sol2", at=T4,
        evidence_refs={"report": "r1"}, payload={"task_id": "Q-2206"},
    ))
    assert reported["execution_state"] == "reported"
    assert store.internal_projection(reported)["active_proof"] is None
    reproved = prove_active(
        store, tmp_path, record_id="wr_report", generation=3,
        event_id="e5", verified_at=T5, at=T5,
    )
    assert store.internal_projection(reproved)["active_proof"] == {
        "event_id": "e5", "seq": 5, "verified_at": T5,
    }

    store.record_event(scoped_event(tmp_path, "wr_lost_reproof", 5, event_id="e1"))
    deliver_with_binding(store, tmp_path, record_id="wr_lost_reproof", generation=5)
    prove_active(store, tmp_path, record_id="wr_lost_reproof", generation=5)
    store.record_event(scoped_event(
        tmp_path, "wr_lost_reproof", 5, event_id="e4", event_type="binding_lost", at=T4,
    ))
    reproved_lost = prove_active(
        store, tmp_path, record_id="wr_lost_reproof", generation=5,
        event_id="e5", verified_at=T5, at=T5,
    )
    assert store.internal_projection(reproved_lost)["active_proof"] == {
        "event_id": "e5", "seq": 5, "verified_at": T5,
    }

    store.record_event(scoped_event(tmp_path, "wr_released", 6, event_id="e1"))
    deliver_with_binding(store, tmp_path, record_id="wr_released", generation=6)
    prove_active(store, tmp_path, record_id="wr_released", generation=6)
    released = store.record_event(close_event_for(
        tmp_path, "wr_released", 6, event_id="e9", event_type="assignment_released",
    ))
    assert released["execution_state"] == "released"
    assert store.internal_projection(released)["active_proof"] is None

    store.record_event(scoped_event(tmp_path, "wr_closed", 4, event_id="e1"))
    deliver_with_binding(store, tmp_path, record_id="wr_closed", generation=4)
    prove_active(store, tmp_path, record_id="wr_closed", generation=4)
    closed = store.record_event(close_event_for(tmp_path, "wr_closed", 4))
    assert closed["execution_state"] == "closed"
    assert store.internal_projection(closed)["active_proof"] is None


def test_q2244_projection_outputs_cannot_mutate_input_or_store(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    record = create_active_record(store, tmp_path)
    before_input = copy.deepcopy(record)
    path = tmp_path / "records" / "dev" / "wr_test.json"
    before_bytes = path.read_bytes()

    details = store.internal_projection(record)
    details["current_binding"]["session_id"] = "mutated"
    details["active_proof"]["verified_at"] = "mutated"
    inventory = store.internal_projection_inventory("dev")
    inventory["records"][0]["current_binding"]["session_id"] = "mutated-again"

    assert record == before_input
    assert store.get("dev", "wr_test") == before_input
    assert path.read_bytes() == before_bytes
    fresh = store.internal_projection(store.get("dev", "wr_test"))
    assert fresh["current_binding"]["session_id"] == "s1"
    assert fresh["active_proof"]["verified_at"] == T2


def write_raw_record(tmp_path, record_id, text):
    team_dir = tmp_path / "records" / "dev"
    team_dir.mkdir(parents=True, exist_ok=True)
    (team_dir / f"{record_id}.json").write_text(text, encoding="utf-8")


def test_q2244_tolerant_inventory_reports_corruption_and_keeps_independent_valid_rows(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    valid = create_active_record(store, tmp_path, record_id="wr_valid", generation=1)
    valid_path = tmp_path / "records" / "dev" / "wr_valid.json"
    valid_data = json.loads(valid_path.read_text(encoding="utf-8"))

    write_raw_record(tmp_path, "wr_a_duplicate", '{"version": 1, "version": 1}')
    foreign = copy.deepcopy(valid_data)
    foreign["team"] = "ops"
    foreign["record_id"] = "wr_b_foreign"
    write_raw_record(tmp_path, "wr_b_foreign", json.dumps(foreign))
    invalid = copy.deepcopy(valid_data)
    invalid["record_id"] = "wr_c_invalid"
    invalid.pop("updated_at")
    write_raw_record(tmp_path, "wr_c_invalid", json.dumps(invalid))
    write_raw_record(tmp_path, "wr_d_malformed", "{not json")

    other_team_event = event(tmp_path, "e-other", record_id="wr_other")
    other_team_event["scope"]["team"] = "ops"
    store.record_event(other_team_event)

    inventory = store.internal_projection_inventory("dev")
    assert inventory["coverage"] == "partial_unknown"
    assert [row["record_id"] for row in inventory["records"]] == ["wr_valid"]
    assert inventory["records"][0]["task_id"] == valid["task_id"]
    assert inventory["diagnostics"] == [
        {"team": "dev", "record_id": "wr_a_duplicate", "coverage": "unknown", "reason": "corrupt_record"},
        {"team": "dev", "record_id": "wr_b_foreign", "coverage": "unknown", "reason": "corrupt_record"},
        {"team": "dev", "record_id": "wr_c_invalid", "coverage": "unknown", "reason": "corrupt_record"},
        {"team": "dev", "record_id": "wr_d_malformed", "coverage": "unknown", "reason": "corrupt_record"},
    ]
    encoded_diagnostics = json.dumps(inventory["diagnostics"])
    assert str(tmp_path) not in encoded_diagnostics
    assert "{not json" not in json.dumps(inventory)
    assert "ops" not in {row["team"] for row in inventory["records"]}

    with pytest.raises(CorruptRecord):
        list(store.iter_records("dev"))
    duplicate_scope = scoped_event(tmp_path, "wr_new", 1, event_id="e-new")
    with pytest.raises(CorruptRecord):
        store.record_event(duplicate_scope)


def test_q2250_nested_json_depth_is_bounded_per_record_corruption(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    valid = create(store, tmp_path)
    valid_path = tmp_path / "records" / "dev" / "wr_test.json"
    valid_bytes = valid_path.read_bytes()

    nested = "[" * 2000 + "0" + "]" * 2000
    write_raw_record(tmp_path, "wr_deep", nested)
    deep_path = tmp_path / "records" / "dev" / "wr_deep.json"
    deep_bytes = deep_path.read_bytes()

    ops_event = event(tmp_path, "e-ops", record_id="wr_ops")
    ops_event["scope"]["team"] = "ops"
    store.record_event(ops_event)
    ops_path = tmp_path / "records" / "ops" / "wr_ops.json"
    ops_bytes = ops_path.read_bytes()

    inventory = store.internal_projection_inventory("dev")
    assert inventory["coverage"] == "partial_unknown"
    assert [row["record_id"] for row in inventory["records"]] == ["wr_test"]
    assert inventory["diagnostics"] == [
        {"team": "dev", "record_id": "wr_deep", "coverage": "unknown", "reason": "corrupt_record"},
    ]
    encoded_diagnostics = json.dumps(inventory["diagnostics"])
    assert str(tmp_path) not in encoded_diagnostics
    assert "[" * 20 not in json.dumps(inventory)

    ops_inventory = store.internal_projection_inventory("ops")
    assert ops_inventory["coverage"] == "complete"
    assert [row["record_id"] for row in ops_inventory["records"]] == ["wr_ops"]

    with pytest.raises(CorruptRecord):
        store.get("dev", "wr_deep")
    with pytest.raises(CorruptRecord):
        list(store.iter_records("dev"))

    duplicate = event(tmp_path, "e-duplicate", record_id="wr_duplicate")
    with pytest.raises(CorruptRecord):
        store.record_event(duplicate)
    assert not (tmp_path / "records" / "dev" / "wr_duplicate.json").exists()
    assert valid_path.read_bytes() == valid_bytes
    assert deep_path.read_bytes() == deep_bytes
    assert ops_path.read_bytes() == ops_bytes
    assert store.get("dev", "wr_test") == valid


def test_q2244_inventory_distinguishes_empty_partial_and_all_unknown_coverage(tmp_path):
    unknown_store = WorkRecordStore(tmp_path / "unknown-records")
    empty = unknown_store.internal_projection_inventory("dev")
    assert empty == {"team": "dev", "repo_root": None, "coverage": "empty", "records": [], "diagnostics": []}

    bad_dir = tmp_path / "unknown-records" / "dev"
    bad_dir.mkdir(parents=True)
    (bad_dir / "wr_bad.json").write_text("{not json", encoding="utf-8")
    unknown = unknown_store.internal_projection_inventory("dev")
    assert unknown["coverage"] == "unknown"
    assert unknown["records"] == []
    assert unknown["diagnostics"] == [
        {"team": "dev", "record_id": "wr_bad", "coverage": "unknown", "reason": "corrupt_record"},
    ]

    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    complete = store.internal_projection_inventory("dev")
    assert complete["coverage"] == "complete"
    assert complete["diagnostics"] == []
    write_raw_record(tmp_path, "wr_bad", "{not json")
    partial = store.internal_projection_inventory("dev")
    assert partial["coverage"] == "partial_unknown"
    assert [row["record_id"] for row in partial["records"]] == ["wr_test"]


def test_q2244_inventory_repo_filter_is_exact_but_never_hides_corrupt_unknowns(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    store.record_event(scoped_event(tmp_path, "wr_one", 1, "repo", event_id="e1"))
    store.record_event(scoped_event(tmp_path, "wr_two", 1, "repo-other", event_id="e2"))
    write_raw_record(tmp_path, "wr_bad", "{not json")

    filtered = store.internal_projection_inventory("dev", repo_root=str(tmp_path / "repo"))
    assert filtered["repo_root"] == os.path.normcase(os.path.normpath(str(tmp_path / "repo")))
    assert [row["record_id"] for row in filtered["records"]] == ["wr_one"]
    assert filtered["diagnostics"] == [
        {"team": "dev", "record_id": "wr_bad", "coverage": "unknown", "reason": "corrupt_record"},
    ]
    assert filtered["coverage"] == "partial_unknown"


def test_q2244_inventory_scope_failures_fail_closed(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    with pytest.raises(InvalidEvent):
        store.internal_projection_inventory("../dev")


def test_q2244_inventory_symlink_scope_failures(tmp_path):
    probe = tmp_path / "symlink-probe"
    probe_file = tmp_path / "probe-file"
    probe_dir = tmp_path / "probe-dir"
    probe_file.write_text("probe", encoding="utf-8")
    probe_dir.mkdir()
    try:
        probe.symlink_to(probe_file)
        probe.unlink()
        probe.symlink_to(probe_dir, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation unavailable")
    else:
        probe.unlink()

    link_root = tmp_path / "root-link"
    real_root = tmp_path / "real-root"
    real_root.mkdir()
    link_root.symlink_to(real_root, target_is_directory=True)
    with pytest.raises(InvalidEvent):
        WorkRecordStore(link_root)

    store = WorkRecordStore(tmp_path / "records")
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    team_dir = tmp_path / "records" / "dev"
    team_dir.mkdir(parents=True)
    (team_dir / "wr_link.json").symlink_to(outside)
    inventory = store.internal_projection_inventory("dev")
    assert inventory["coverage"] == "unknown"
    assert inventory["diagnostics"] == [
        {"team": "dev", "record_id": "wr_link", "coverage": "unknown", "reason": "corrupt_record"},
    ]

    team_link = tmp_path / "records" / "ops"
    team_link.symlink_to(team_dir, target_is_directory=True)
    with pytest.raises(InvalidEvent):
        store.internal_projection_inventory("ops")


def test_q2244_inventory_unreadable_scope_and_invalid_record_filename_fail_closed(tmp_path, monkeypatch):
    team_root = tmp_path / "team-unreadable"
    team_dir = team_root / "dev"
    team_dir.mkdir(parents=True)
    store = WorkRecordStore(team_root)
    create(store, tmp_path)
    team_positive = store.internal_projection_inventory("dev")
    assert team_positive["coverage"] == "complete"
    assert [row["record_id"] for row in team_positive["records"]] == ["wr_test"]

    root = tmp_path / "root-unreadable"
    root_team = root / "dev"
    root_team.mkdir(parents=True)
    root_store = WorkRecordStore(root)
    create(root_store, tmp_path)
    root_positive = root_store.internal_projection_inventory("dev")
    assert root_positive["coverage"] == "complete"
    assert [row["record_id"] for row in root_positive["records"]] == ["wr_test"]

    real_listdir = os.listdir
    unreadable = {team_dir, root_team}

    def raising_listdir(path):
        if type(team_dir)(path) in unreadable:
            raise PermissionError("synthetic scope denial")
        return real_listdir(path)

    import hx.work_record as work_record_mod
    monkeypatch.setattr(work_record_mod.os, "listdir", raising_listdir)
    with pytest.raises(InvalidEvent, match="unreadable"):
        store.internal_projection_inventory("dev")
    with pytest.raises(InvalidEvent, match="unreadable"):
        root_store.internal_projection_inventory("dev")
    monkeypatch.undo()
    assert store.internal_projection_inventory("dev")["coverage"] == "complete"
    assert root_store.internal_projection_inventory("dev")["coverage"] == "complete"

    named = WorkRecordStore(tmp_path / "named-records")
    named_dir = tmp_path / "named-records" / "dev"
    named_dir.mkdir(parents=True)
    (named_dir / "notes.json").write_text("{}", encoding="utf-8")
    with pytest.raises(CorruptRecord, match="filename"):
        named.internal_projection_inventory("dev")


def test_q2244_inventory_disappearing_record_is_unknown_not_empty(tmp_path, monkeypatch):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    victim = tmp_path / "records" / "dev" / "wr_test.json"
    team_dir = tmp_path / "records" / "dev"
    real_listdir = os.listdir

    def disappearing_listdir(path):
        names = real_listdir(path)
        if type(team_dir)(path) == team_dir and victim.exists():
            victim.unlink()
        return names

    import hx.work_record as work_record_mod
    monkeypatch.setattr(work_record_mod.os, "listdir", disappearing_listdir)
    inventory = store.internal_projection_inventory("dev")
    assert inventory["coverage"] == "unknown"
    assert inventory["records"] == []
    assert inventory["diagnostics"] == [
        {"team": "dev", "record_id": "wr_test", "coverage": "unknown", "reason": "corrupt_record"},
    ]


# ---------------------------------------------------------------------------
# Q-2284 corrected independent synthetic acceptance probes for the Q-2206
# work-record core (supersedes the Q-2281 appended section, which is replaced
# wholesale; every byte above this line is the untouched original prefix).
# Each probe asserts the contract-correct behavior named in its docstring.
# Hard-contract reds are deliverables; policy-characterization probes are
# labeled POLICY in their names and reported separately from hard findings.
# ---------------------------------------------------------------------------

import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def q2284_intent(tmp_path, refs=None, **overrides):
    """Initial intent event with explicit control over evidence refs."""
    return event(tmp_path, evidence_refs={"outbox": "out-1"} if refs is None else refs, **overrides)


def q2284_delivered_event(tmp_path, refs, event_id="e2"):
    return event(
        tmp_path, event_id, "brief_delivered",
        evidence_refs=refs,
        payload={"binding": binding(tmp_path), "task_id": "Q-2206"},
    )


def q2284_path(tmp_path):
    return tmp_path / "records" / "dev" / "wr_test.json"


def q2281_write_valid_closed(store, tmp_path):
    """Writer-produced valid terminal history: intent -> delivered -> closed."""
    create(store, tmp_path)
    store.record_event(q2284_delivered_event(tmp_path, {"outbox": "out-1"}))
    closed = store.record_event(event(
        tmp_path, "e3", "assignment_closed",
        evidence_refs={"report": "rep-1"},
        payload={"task_id": "Q-2206"},
    ))
    assert closed["execution_state"] == "closed"
    return closed


def q2281_rewrite(tmp_path, mutate):
    path = q2284_path(tmp_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


# --- Area 1: durable delivery-event evidence ---------------------------------

def test_q2284_genuinely_empty_initial_and_delivery_refs_proof_refused(tmp_path):
    """Contract: verified active requires positive durable delivery. With a
    genuinely empty initial event AND an evidence-free delivery event, no
    durable delivery evidence exists anywhere; verified active must be refused
    with no mutation."""
    store = WorkRecordStore(tmp_path / "records")
    store.record_event(q2284_intent(tmp_path, refs={}))
    pre_delivery_bytes = q2284_path(tmp_path).read_bytes()
    delivery_refused = False
    try:
        store.record_event(q2284_delivered_event(tmp_path, {}))
    except InvalidEvent:
        delivery_refused = True
    if delivery_refused:
        # legitimate early typed refusal of the evidence-free delivery itself:
        # bytes exactly unchanged relative to immediately before that call
        assert q2284_path(tmp_path).read_bytes() == pre_delivery_bytes
        assert store.get("dev", "wr_test")["execution_state"] != "active_verified"
        return
    before_bytes = q2284_path(tmp_path).read_bytes()
    before = store.get("dev", "wr_test")
    with pytest.raises(InvalidEvent):
        store.record_event(event(
            tmp_path, "e3", "active_verified",
            payload={"proof": proof(tmp_path)},
        ))
    after = store.get("dev", "wr_test")
    assert after["execution_state"] != "active_verified"
    assert after == before
    assert q2284_path(tmp_path).read_bytes() == before_bytes


def test_q2284_distinct_nonempty_intent_refs_but_empty_delivery_refs_refused(tmp_path):
    """Distinct nonempty durable evidence on the INTENT event is not delivery
    evidence: an evidence-free delivery event still must not ground verified
    active."""
    store = WorkRecordStore(tmp_path / "records")
    store.record_event(q2284_intent(tmp_path, refs={"intent_ref": "i-1"}))
    pre_delivery_bytes = q2284_path(tmp_path).read_bytes()
    delivery_refused = False
    try:
        store.record_event(q2284_delivered_event(tmp_path, {}))
    except InvalidEvent:
        delivery_refused = True
    if delivery_refused:
        assert q2284_path(tmp_path).read_bytes() == pre_delivery_bytes
        assert store.get("dev", "wr_test")["execution_state"] != "active_verified"
        return
    pre_proof_bytes = q2284_path(tmp_path).read_bytes()
    with pytest.raises(InvalidEvent):
        store.record_event(event(
            tmp_path, "e3", "active_verified",
            payload={"proof": proof(tmp_path)},
        ))
    assert store.get("dev", "wr_test")["execution_state"] != "active_verified"
    assert q2284_path(tmp_path).read_bytes() == pre_proof_bytes


def test_q2284_positive_exact_proof_with_distinct_durable_delivery_ref(tmp_path):
    """Positive control: distinct nonempty durable evidence on the delivery
    event plus exact task/binding proof verifies cleanly."""
    store = WorkRecordStore(tmp_path / "records")
    store.record_event(q2284_intent(tmp_path, refs={"intent_ref": "i-1"}))
    store.record_event(q2284_delivered_event(tmp_path, {"delivery_ref": "d-1"}))
    verified = store.record_event(event(
        tmp_path, "e3", "active_verified",
        payload={"proof": proof(tmp_path)},
    ))
    assert verified["execution_state"] == "active_verified"
    assert verified["health_state"] == "ok"
    assert verified["evidence"]["delivery_ref"] == "d-1"
    assert verified["evidence"]["intent_ref"] == "i-1"


def test_q2284_null_only_delivery_fresh_key_never_produces_verified_active(tmp_path):
    """Null-only delivery evidence on a FRESH key (no collision with existing
    evidence) is absent durable evidence. Either the delivery itself is
    refused early or the subsequent exact proof is refused; both are safe.
    What must never happen is verified active."""
    store = WorkRecordStore(tmp_path / "records")
    store.record_event(q2284_intent(tmp_path, refs={"intent_ref": "i-1"}))
    pre_delivery_bytes = q2284_path(tmp_path).read_bytes()
    delivery_refused = False
    try:
        store.record_event(q2284_delivered_event(tmp_path, {"delivery_proof": None}))
    except InvalidEvent:
        delivery_refused = True
    if delivery_refused:
        # early typed refusal: bytes exactly unchanged relative to immediately
        # before the delivery call, and verified active impossible
        assert q2284_path(tmp_path).read_bytes() == pre_delivery_bytes
        assert store.get("dev", "wr_test")["execution_state"] != "active_verified"
        return
    pre_proof_bytes = q2284_path(tmp_path).read_bytes()
    proof_refused = False
    try:
        store.record_event(event(
            tmp_path, "e3", "active_verified",
            payload={"proof": proof(tmp_path)},
        ))
    except InvalidEvent:
        proof_refused = True
    record = store.get("dev", "wr_test")
    assert proof_refused, "neither the null-only delivery nor the subsequent active proof was refused"
    # bytes exactly unchanged relative to immediately before the rejected proof
    assert q2284_path(tmp_path).read_bytes() == pre_proof_bytes
    # hard requirement regardless of which refusal point the contract picks:
    assert record["execution_state"] != "active_verified"


def test_q2284_null_only_report_refs_refused_no_mutation(tmp_path):
    """A report carrying only null refs has no durable evidence; it must be
    refused with the record byte-identical."""
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    store.record_event(q2284_delivered_event(tmp_path, {"delivery_ref": "d-1"}))
    before_bytes = q2284_path(tmp_path).read_bytes()
    with pytest.raises(InvalidEvent):
        store.record_event(event(
            tmp_path, "e3", "report_accepted",
            actor="dev-sol2",
            evidence_refs={"report_ref": None},
            payload={"task_id": "Q-2206"},
        ))
    record = store.get("dev", "wr_test")
    assert record["execution_state"] != "reported"
    assert q2284_path(tmp_path).read_bytes() == before_bytes


def test_q2284_null_only_close_refs_refused_no_mutation(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    store.record_event(q2284_delivered_event(tmp_path, {"delivery_ref": "d-1"}))
    before_bytes = q2284_path(tmp_path).read_bytes()
    with pytest.raises(InvalidEvent):
        store.record_event(event(
            tmp_path, "e3", "assignment_closed",
            evidence_refs={"close_ref": None},
            payload={"task_id": "Q-2206"},
        ))
    record = store.get("dev", "wr_test")
    assert record["execution_state"] not in {"closed", "released", "failed", "cancelled"}
    assert q2284_path(tmp_path).read_bytes() == before_bytes


def test_q2284_policy_mixed_null_and_real_ref_close_characterization(tmp_path):
    """POLICY characterization, not a hard finding: a close carrying one real
    nonempty ref alongside a separate null-valued key. The null key is
    optional-schema noise; whether it may coexist with genuine evidence is an
    unspecified schema-policy question reported separately. This probe only
    requires that IF the close is accepted, the real ref is what grounds it,
    and IF refused, bytes are unchanged."""
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    store.record_event(q2284_delivered_event(tmp_path, {"delivery_ref": "d-1"}))
    before_bytes = q2284_path(tmp_path).read_bytes()
    try:
        closed = store.record_event(event(
            tmp_path, "e3", "assignment_closed",
            evidence_refs={"report": "rep-1", "optional_note": None},
            payload={"task_id": "Q-2206"},
        ))
    except InvalidEvent:
        assert q2284_path(tmp_path).read_bytes() == before_bytes
        return
    assert closed["execution_state"] == "closed"
    assert closed["evidence"]["report"] == "rep-1"


# --- Area 2: writer/replay symmetry ------------------------------------------

def q2284_append_second_terminal(tmp_path):
    """Craft a writer-impossible yet internally consistent history: a fresh
    terminal transition after a valid close."""
    def mutate(data):
        seq = data["transitions"][-1]["seq"] + 1
        at = "2026-12-20T09:00:00+00:00"
        data["transitions"].append({
            "seq": seq,
            "event_id": "e4-forged-second-terminal",
            "type": "assignment_cancelled",
            "at": at,
            "actor": "dev-lead",
            "owner": None,
            "transport_target": None,
            "evidence_refs": {"report": "rep-1"},
            "payload": {"task_id": "Q-2206"},
        })
        data["generation"] = len(data["transitions"])
        data["updated_at"] = at
        data["closed_at"] = at
        data["execution_state"] = "cancelled"
    return q2281_rewrite(tmp_path, mutate)


def q2284_corrupted_closed_store(tmp_path):
    """Healthy neighbor written FIRST, then the victim corrupted: exact setup
    the correction requires."""
    store = WorkRecordStore(tmp_path / "records")
    neighbor = event(tmp_path, "n1", record_id="wr_neighbor")
    neighbor["scope"] = dict(neighbor["scope"], task_id="Q-9999")
    store.record_event(neighbor)
    q2281_write_valid_closed(store, tmp_path)
    q2284_append_second_terminal(tmp_path)
    return store


def test_q2284_control_writer_rejects_fresh_transition_after_terminal(tmp_path):
    """Positive control: the public writer refuses fresh transitions after a
    terminal state — the crafted double-terminal history is writer-impossible."""
    store = WorkRecordStore(tmp_path / "records")
    q2281_write_valid_closed(store, tmp_path)
    with pytest.raises(TerminalRegression):
        store.record_event(event(
            tmp_path, "e4", "assignment_cancelled",
            evidence_refs={"report": "rep-1"},
            payload={"task_id": "Q-2206"},
        ))
    with pytest.raises(TerminalRegression):
        store.record_event(event(tmp_path, "e5", "brief_queued"))


def test_q2284_double_terminal_typed_corruption_on_read(tmp_path):
    """A writer-impossible terminal-after-terminal history must fail as typed
    corruption on direct read rather than validate."""
    store = q2284_corrupted_closed_store(tmp_path)
    with pytest.raises(CorruptRecord):
        store.get("dev", "wr_test")


def test_q2284_double_terminal_typed_corruption_on_strict_iteration(tmp_path):
    store = q2284_corrupted_closed_store(tmp_path)
# exactly one strict iteration, inside the typed assertion: the impossible
    # history must produce CorruptRecord, never silent omission nor a healthy row
    with pytest.raises(CorruptRecord):
        list(store.iter_records("dev"))


def test_q2284_double_terminal_typed_corruption_on_project(tmp_path):
    store = q2284_corrupted_closed_store(tmp_path)
    data = json.loads(q2284_path(tmp_path).read_text(encoding="utf-8"))
    with pytest.raises(CorruptRecord):
        store.project(data)


def test_q2284_double_terminal_typed_corruption_on_internal_projection(tmp_path):
    store = q2284_corrupted_closed_store(tmp_path)
    data = json.loads(q2284_path(tmp_path).read_text(encoding="utf-8"))
    with pytest.raises(CorruptRecord):
        store.internal_projection(data)


def test_q2284_double_terminal_inventory_unknown_neighbor_healthy_bytes_preserved(tmp_path):
    """Tolerant inventory: the impossible history is unknown coverage, the
    healthy neighbor (written BEFORE corruption) still enumerates, and the
    forged bytes are never rewritten."""
    store = q2284_corrupted_closed_store(tmp_path)
    forged_bytes = q2284_path(tmp_path).read_bytes()
    inventory = store.internal_projection_inventory("dev")
    assert inventory["coverage"] == "partial_unknown"
    assert [row["record_id"] for row in inventory["records"]] == ["wr_neighbor"]
    assert inventory["diagnostics"] == [
        {"team": "dev", "record_id": "wr_test", "coverage": "unknown", "reason": "corrupt_record"},
    ]
    assert q2284_path(tmp_path).read_bytes() == forged_bytes


def test_q2284_writer_refuses_to_mutate_corrupted_record_preserving_bytes(tmp_path):
    """The writer must refuse any new event for the corrupted record rather
    than silently replace or repair it."""
    store = q2284_corrupted_closed_store(tmp_path)
    forged_bytes = q2284_path(tmp_path).read_bytes()
    # the writer must diagnose the forged history AS corruption — a terminal or
    # invalid-event refusal would mean the writer mistook forged bytes for a
    # genuine record state rather than detecting writer-impossible history
    with pytest.raises(CorruptRecord):
        store.record_event(event(tmp_path, "e9", "brief_queued"))
    assert q2284_path(tmp_path).read_bytes() == forged_bytes


def q2284_forge_conflict(tmp_path, conflicting_id, rejected):
    def mutate(data):
        seq = data["transitions"][-1]["seq"] + 1
        at = "2026-12-20T09:00:00+00:00"
        data["transitions"].append({
            "seq": seq,
            "event_id": f"conflict:forged:{seq}",
            "type": "evidence_conflict",
            "at": at,
            "actor": "dev-lead",
            "owner": None,
            "transport_target": None,
            "evidence_refs": {},
            "payload": {"conflicting_event_id": conflicting_id, "rejected_event": rejected},
        })
        data["conflicts"].append({"event_id": conflicting_id, "event": rejected})
        data["health_state"] = "conflicting_evidence"
        data["generation"] = len(data["transitions"])
        data["updated_at"] = at
    return q2281_rewrite(tmp_path, mutate)


def test_q2284_forged_conflict_nonexistent_prior_id_typed_corruption(tmp_path):
    """An evidence_conflict naming a conflicting_event_id no prior transition
    carries is writer-impossible and must not validate."""
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    q2284_forge_conflict(tmp_path, "no-such-prior-event", {"event_id": "no-such-prior-event", "type": "brief_intended"})
    with pytest.raises(CorruptRecord):
        store.get("dev", "wr_test")


def test_q2284_forged_conflict_malformed_rejected_event_typed_corruption(tmp_path):
    """A conflict whose rejected_event is not a complete canonical event is
    writer-impossible (the writer always stores the full canonical event)."""
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    q2284_forge_conflict(tmp_path, "e1", {"event_id": "e1"})
    with pytest.raises(CorruptRecord):
        store.get("dev", "wr_test")


def test_q2284_forged_conflict_identical_rejected_event_typed_corruption(tmp_path):
    """A conflict whose rejected event is byte-identical to the stored event
    it names is writer-impossible: identical events deduplicate, they never
    conflict."""
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    original = store.get("dev", "wr_test")["transitions"][0]
    identical = {
        "event_id": original["event_id"],
        "type": original["type"],
        "at": original["at"],
        "actor": original["actor"],
        "owner": original["owner"],
        "transport_target": original["transport_target"],
        "evidence_refs": original["evidence_refs"],
        "payload": original["payload"],
    }
    q2284_forge_conflict(tmp_path, "e1", identical)
    with pytest.raises(CorruptRecord):
        store.get("dev", "wr_test")


def test_q2284_control_genuine_conflict_history_validates(tmp_path):
    """Positive control: a writer-produced genuine conflict history is valid."""
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    conflicting = event(tmp_path)
    conflicting["actor"] = "someone-else"
    store.record_event(conflicting)
    record = store.get("dev", "wr_test")
    assert record["health_state"] == "conflicting_evidence"
    assert record["transitions"][-1]["type"] == "evidence_conflict"


def test_q2284_control_normal_terminal_history_validates(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    q2281_write_valid_closed(store, tmp_path)
    record = store.get("dev", "wr_test")
    assert record["execution_state"] == "closed"
    assert record["generation"] == 3


# --- Area 3: exact evidence typing and CAS -----------------------------------

def test_q2284_control_exact_duplicate_is_idempotent(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    first = create(store, tmp_path)
    again = store.record_event(event(tmp_path))
    assert again["generation"] == first["generation"] == 1
    assert again["conflicts"] == []


def test_q2284_bool_vs_int_evidence_same_id_is_explicit_conflict(tmp_path):
    """HARD contract: true and 1 are DISTINCT JSON types. A same-id event whose
    evidence differs only by int-vs-bool is contradictory evidence and must
    produce an explicit conflict — never silent dedup via Python True == 1."""
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    first = event(tmp_path, "e2", "brief_queued", evidence_refs={"marker": 1})
    store.record_event(first)
    contradictory = event(tmp_path, "e2", "brief_queued", evidence_refs={"marker": True})
    changed = store.record_event(contradictory)
    assert changed["conflicts"], "int-vs-bool collapse: contradictory event silently deduplicated"
    assert changed["health_state"] == "conflicting_evidence"


def test_q2284_bool_vs_int_payload_same_id_is_explicit_conflict(tmp_path):
    """HARD contract: the same distinct-JSON-type requirement applies inside
    payloads."""
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    first = event(tmp_path, "e2", "brief_queued", payload={"flag": 1})
    store.record_event(first)
    contradictory = event(tmp_path, "e2", "brief_queued", payload={"flag": True})
    changed = store.record_event(contradictory)
    assert changed["conflicts"], "int-vs-bool payload collapse: contradictory event silently deduplicated"


def test_q2284_immutable_evidence_bool_int_type_change_rejected_or_preserved(tmp_path):
    """HARD contract: an immutable evidence key reappearing with a distinct
    JSON type (1 vs true) must be rejected or must preserve the stored exact
    type — never silently overwritten, because Python True == 1 is not JSON
    type identity."""
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    store.record_event(event(tmp_path, "e2", "brief_queued", evidence_refs={"marker": 1}))
    before = store.get("dev", "wr_test")
    try:
        store.record_event(event(tmp_path, "e3", "brief_held", evidence_refs={"marker": True}))
    except InvalidEvent:
        pass  # rejection is contract-correct
    after = store.get("dev", "wr_test")
    assert after["evidence"]["marker"] == 1
    assert type(after["evidence"]["marker"]) is int, (
        f"immutable evidence silently overwritten across JSON types: "
        f"{after['evidence']['marker']!r} ({type(after['evidence']['marker']).__name__})"
    )


def test_q2284_policy_int_vs_float_evidence_same_id_characterization(tmp_path):
    """POLICY characterization, not a hard claim: 1 and 1.0 are both JSON
    numbers — whether they are the same evidence value is a representation
    policy no ratified contract decides. This probe documents behavior; either
    conflict or dedup is reportable, silent corruption is not."""
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    first = event(tmp_path, "e2", "brief_queued", evidence_refs={"marker": 1})
    store.record_event(first)
    variant = event(tmp_path, "e2", "brief_queued", evidence_refs={"marker": 1.0})
    changed = store.record_event(variant)
    # characterization invariant: whatever the policy, the outcome must be one
    # of the two explicit semantics — never a partially merged or corrupt state
    if changed["conflicts"]:
        assert changed["health_state"] == "conflicting_evidence"
    else:
        assert changed["generation"] == 2  # exact dedup: no new transition
        assert len(changed["transitions"]) == 2


def test_q2284_policy_cas_bool_float_characterization(tmp_path):
    """POLICY characterization: whether expected_generation is strictly
    int-typed is unspecified. True/1.0 satisfying generation 1 is documented
    here; the hard requirement is only that acceptance never corrupts the
    generation sequence."""
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    for weird in (True, 1.0):
        try:
            changed = store.record_event(
                event(tmp_path, f"e-cas-{weird}", "brief_queued"),
                expected_generation=weird,
            )
        except (InvalidEvent, GenerationConflict):
            continue  # strict typing: acceptable policy
        assert changed["generation"] == len(changed["transitions"])
        assert [t["seq"] for t in changed["transitions"]] == list(range(1, len(changed["transitions"]) + 1))
        return
    # both rejected: also acceptable strict policy, nothing further to assert


def test_q2284_control_cas_valid_integer_and_none(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    created = store.record_event(event(tmp_path), expected_generation=0)
    assert created["generation"] == 1
    changed = store.record_event(event(tmp_path, "e2", "brief_queued"), expected_generation=1)
    assert changed["generation"] == 2
    free = store.record_event(event(tmp_path, "e3", "brief_held"), expected_generation=None)
    assert free["generation"] == 3


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")], ids=["nan", "plus-inf", "minus-inf"])
def test_q2284_nonfinite_evidence_ref_rejected_no_invalid_bytes(tmp_path, bad):
    """HARD contract: NaN/Infinity are not strict JSON. They must be refused at
    the input boundary; no invalid bytes may be persisted or later read as a
    valid record."""
    store = WorkRecordStore(tmp_path / "records")
    with pytest.raises(InvalidEvent):
        store.record_event(event(
            tmp_path, evidence_refs={"outbox": "out-1", "measure": bad},
        ))
    assert store.get("dev", "wr_test") is None


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")], ids=["nan", "plus-inf", "minus-inf"])
def test_q2284_nonfinite_payload_rejected_no_invalid_bytes(tmp_path, bad):
    """HARD contract: same strict-JSON boundary for payloads."""
    store = WorkRecordStore(tmp_path / "records")
    with pytest.raises(InvalidEvent):
        store.record_event(event(tmp_path, payload={"value": bad}))
    assert store.get("dev", "wr_test") is None


def test_q2284_control_finite_ordinary_scalar_refs_accepted(tmp_path):
    """Positive control: finite str/int/float/bool refs are valid."""
    store = WorkRecordStore(tmp_path / "records")
    created = store.record_event(event(
        tmp_path, evidence_refs={"outbox": "out-1", "attempt": 3, "ratio": 1.5, "ok": True},
    ))
    assert created["evidence"]["ratio"] == 1.5
    assert type(created["evidence"]["attempt"]) is int
    assert type(created["evidence"]["ok"]) is bool


# --- Area 4: synchronized independent processes and controlled interruption ---

Q2284_CHILD_WRITE = (
    "import json, sys, time\n"
    f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
    "from pathlib import Path\n"
    "from hx.work_record import WorkRecordStore\n"
    "root, payload, expected, barrier = sys.argv[1], sys.argv[2], sys.argv[3], Path(sys.argv[4])\n"
    "(barrier / (sys.argv[5] + '.ready')).write_text('ready')\n"
    "deadline = time.monotonic() + 20\n"
    "while not (barrier / 'start').exists() and time.monotonic() < deadline:\n"
    "    time.sleep(0.005)\n"
    "if not (barrier / 'start').exists():\n"
    "    print('err BarrierTimeout'); sys.exit(0)\n"
    "store = WorkRecordStore(root)\n"
    "try:\n"
    "    result = store.record_event(json.loads(payload), expected_generation=int(expected))\n"
    "    print('ok', result['generation'])\n"
    "except Exception as exc:\n"
    "    print('err', type(exc).__name__)\n"
)


def q2284_synchronized_children(tmp_path, jobs, timeout=30):
    """Start all children behind a barrier, release simultaneously, bounded
    waits, and always terminate/reap test-owned children."""
    root = tmp_path / "records"
    root.mkdir(exist_ok=True)
    barrier = tmp_path / "barrier"
    barrier.mkdir(exist_ok=True)
    procs = []
    try:
        for name, payload, expected in jobs:
            child = tmp_path / f"child_{name}.py"
            child.write_text(Q2284_CHILD_WRITE, encoding="utf-8")
            procs.append((name, subprocess.Popen(
                [sys.executable, str(child), str(root), payload, str(expected), str(barrier), name],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=str(REPO_ROOT),
            )))
        deadline = time.monotonic() + 20
        for name, _, _ in jobs:
            while not (barrier / f"{name}.ready").exists():
                if time.monotonic() > deadline:
                    raise AssertionError(f"child {name} never reached barrier")
                time.sleep(0.005)
        (barrier / "start").write_text("go")
        outcomes = {}
        for name, proc in procs:
            try:
                out, err = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                out, err = proc.communicate(timeout=5)
                raise AssertionError(f"child {name} exceeded bounded wait: {err.decode()}")
            assert proc.returncode == 0, err.decode()
            outcomes[name] = out.decode().strip()
        return outcomes, root
    finally:
        for name, proc in procs:
            if proc.poll() is None:
                proc.kill()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass


def test_q2284_sync_subprocesses_duplicate_same_event_idempotent(tmp_path):
    """Actually synchronized independent processes writing the exact same
    event: all succeed idempotently at generation 1, exactly one record file."""
    payload = json.dumps(event(tmp_path))
    jobs = [(f"dup{i}", payload, 0) for i in range(4)]
    outcomes, root = q2284_synchronized_children(tmp_path, jobs)
    assert all(line.startswith("ok 1") for line in outcomes.values()), outcomes
    files = list((root / "dev").glob("*.json"))
    assert len(files) == 1
    stored = json.loads(files[0].read_text(encoding="utf-8"))
    assert stored["generation"] == 1
    assert len(stored["transitions"]) == 1


def test_q2284_sync_subprocesses_distinct_record_ids_same_scope_exactly_one_winner(tmp_path):
    """Two synchronized processes racing different record ids for the same
    assignment scope: exactly one wins; the loser gets the typed scope
    refusal; only the winner's file exists; the loser retrying its exact same
    event is refused identically (scope ownership unchanged)."""
    first = event(tmp_path, "s1", record_id="wr_alpha")
    second = event(tmp_path, "s2", record_id="wr_beta")
    jobs = [("alpha", json.dumps(first), 0), ("beta", json.dumps(second), 0)]
    outcomes, root = q2284_synchronized_children(tmp_path, jobs)
    winners = {k: v for k, v in outcomes.items() if v.startswith("ok")}
    losers = {k: v for k, v in outcomes.items() if v.startswith("err")}
    assert len(winners) == 1 and len(losers) == 1, outcomes
    assert all("InvalidEvent" in v for v in losers.values()), outcomes
    files = sorted((root / "dev").glob("*.json"))
    assert len(files) == 1, [f.name for f in files]
    # loser retry with the exact same event: same typed refusal, unchanged store
    retry_outcomes, _ = q2284_synchronized_children(
        tmp_path, [("retry", json.dumps(second if "beta" in losers else first), 0)],
    )
    assert "InvalidEvent" in retry_outcomes["retry"], retry_outcomes
    assert len(list((root / "dev").glob("*.json"))) == 1


def test_q2284_sync_subprocesses_competing_cas_exactly_one_winner(tmp_path):
    """Two synchronized processes appending different events at the same
    expected generation: exactly one wins, the loser gets GenerationConflict,
    stored history carries exactly one of the two events with no duplicate
    generation; the loser retrying its exact event without CAS appends
    cleanly once."""
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    ev_a = event(tmp_path, "cas-a", "brief_queued")
    ev_b = event(tmp_path, "cas-b", "brief_held")
    jobs = [("casa", json.dumps(ev_a), 1), ("casb", json.dumps(ev_b), 1)]
    outcomes, root = q2284_synchronized_children(tmp_path, jobs)
    winners = {k: v for k, v in outcomes.items() if v.startswith("ok 2")}
    losers = {k: v for k, v in outcomes.items() if "GenerationConflict" in v}
    assert len(winners) == 1 and len(losers) == 1, outcomes
    stored = store.get("dev", "wr_test")
    assert stored["generation"] == 2
    ids = [t["event_id"] for t in stored["transitions"]]
    assert ("cas-a" in ids) != ("cas-b" in ids), ids
    assert len(set(ids)) == len(ids)
    loser_event = ev_b if "casb" in losers else ev_a
    retry = store.record_event(loser_event)
    assert retry["generation"] == 3
    ids = [t["event_id"] for t in retry["transitions"]]
    assert sorted(ids) == sorted(["e1", "cas-a", "cas-b"])
    again = store.record_event(loser_event)
    assert again["generation"] == 3  # exact repeat idempotent
    assert len(again["transitions"]) == 3


def test_q2284_sync_subprocesses_separate_scopes_independent(tmp_path):
    """Positive control: distinct scopes never interfere."""
    ev_a = event(tmp_path, "i1", record_id="wr_alpha")
    ev_b = event(tmp_path, "i2", record_id="wr_beta")
    ev_b["scope"] = dict(ev_b["scope"], task_id="Q-9999")
    jobs = [("inda", json.dumps(ev_a), 0), ("indb", json.dumps(ev_b), 0)]
    outcomes, root = q2284_synchronized_children(tmp_path, jobs)
    assert all(line.startswith("ok 1") for line in outcomes.values()), outcomes
    assert len(list((root / "dev").glob("*.json"))) == 2


Q2284_CHILD_PAUSED = (
    "import json, sys, time, os\n"
    f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
    "from pathlib import Path\n"
    "import hx.work_record as wrm\n"
    "from hx.work_record import WorkRecordStore\n"
    "root, payload, barrier = sys.argv[1], sys.argv[2], Path(sys.argv[3])\n"
    "real_replace = wrm.os.replace\n"
    "def pausing_replace(src, dst):\n"
    "    (barrier / 'at-replace').write_text('paused')\n"
    "    deadline = time.monotonic() + 25\n"
    "    while not (barrier / 'release').exists() and time.monotonic() < deadline:\n"
    "        time.sleep(0.01)\n"
    "    return real_replace(src, dst)\n"
    "wrm.os.replace = pausing_replace\n"
    "store = WorkRecordStore(root)\n"
    "result = store.record_event(json.loads(payload))\n"
    "print('ok', result['generation'])\n"
)


def test_q2284_child_terminated_before_replace_original_bytes_complete(tmp_path):
    """A child terminated while paused at the pre-replacement boundary leaves
    the original record complete and unchanged; a fresh exact retry succeeds
    with no duplicate generation. No production hooks: the pause is injected
    entirely inside the test-owned child. Leftover scratch temp files, if any,
    are reported as observations — no cleanup guarantee is invented."""
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    before_bytes = q2284_path(tmp_path).read_bytes()
    barrier = tmp_path / "barrier"
    barrier.mkdir()
    child = tmp_path / "child_paused.py"
    child.write_text(Q2284_CHILD_PAUSED, encoding="utf-8")
    payload = json.dumps(event(tmp_path, "e2", "brief_queued"))
    proc = subprocess.Popen(
        [sys.executable, str(child), str(tmp_path / "records"), payload, str(barrier)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=str(REPO_ROOT),
    )
    try:
        deadline = time.monotonic() + 20
        while not (barrier / "at-replace").exists():
            if time.monotonic() > deadline:
                raise AssertionError("child never reached the pre-replace boundary")
            time.sleep(0.005)
        proc.terminate()  # test-owned child only
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
    assert q2284_path(tmp_path).read_bytes() == before_bytes
    leftover = [p.name for p in (tmp_path / "records" / "dev").iterdir() if p.name != "wr_test.json"]
    # observation only: leftover scratch temp files are recorded in the test
    # output, never asserted away — the contract guarantees the ORIGINAL bytes,
    # not temp-file cleanup after an abrupt termination.
    if leftover:
        print(f"observed leftover scratch temp files after termination: {leftover}")
    retry = store.record_event(event(tmp_path, "e2", "brief_queued"), expected_generation=1)
    assert retry["generation"] == 2
    again = store.record_event(event(tmp_path, "e2", "brief_queued"))
    assert again["generation"] == 2
    assert len(again["transitions"]) == 2


@pytest.mark.skipif(os.name == "nt", reason="Windows cannot open a directory to fsync it, so the injected failure is never reached")
def test_q2284_post_replace_fsync_error_repeat_event_complete_and_idempotent(tmp_path):
    """A failure after the replacement (directory fsync) means the write did
    land; repeating the exact event must be idempotent and the stored JSON
    complete with no duplicate generation. This is an injected fsync failure,
    not a power-loss proof."""
    import hx.work_record as work_record_mod
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    real_fsync = work_record_mod.os.fsync
    real_replace = work_record_mod.os.replace
    state = {"replaced": False}

    def tracking_replace(src, dst):
        state["replaced"] = True
        return real_replace(src, dst)

    def failing_fsync(fd):
        if state["replaced"]:
            raise OSError("injected post-replace fsync failure")
        return real_fsync(fd)

    work_record_mod.os.replace = tracking_replace
    work_record_mod.os.fsync = failing_fsync
    try:
        with pytest.raises(OSError):
            store.record_event(event(tmp_path, "e2", "brief_queued"), expected_generation=1)
    finally:
        work_record_mod.os.replace = real_replace
        work_record_mod.os.fsync = real_fsync
    data = json.loads(q2284_path(tmp_path).read_text(encoding="utf-8"))
    assert data["generation"] == 2
    repeat = store.record_event(event(tmp_path, "e2", "brief_queued"))
    assert repeat["generation"] == 2
    assert len(repeat["transitions"]) == 2
    assert [t["seq"] for t in repeat["transitions"]] == [1, 2]


# --- Area 5: strict iteration diagnostics, disappearance, filename policy -----

def test_q2284_strict_iteration_enumeration_permission_error_typed(tmp_path, monkeypatch):
    """Targeted injection of an enumeration PermissionError (independent of
    privileged chmod): strict iteration must surface a typed diagnostic, never
    a false empty inventory. Positive iteration verified before and after."""
    import hx.work_record as work_record_mod
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    assert [r["record_id"] for r in store.iter_records("dev")] == ["wr_test"]
    team_dir = tmp_path / "records" / "dev"
    real_glob = Path.glob

    def denying_glob(self, pattern):
        if self == team_dir:
            raise PermissionError("injected enumeration denial")
        return real_glob(self, pattern)

    monkeypatch.setattr(Path, "glob", denying_glob)
    with pytest.raises((InvalidEvent, CorruptRecord)):
        list(store.iter_records("dev"))
    monkeypatch.undo()
    assert [r["record_id"] for r in store.iter_records("dev")] == ["wr_test"]


def test_q2284_control_legitimately_absent_team_is_empty(tmp_path):
    """Positive control: a genuinely absent team scope is empty, not an error."""
    store = WorkRecordStore(tmp_path / "records")
    assert list(store.iter_records("dev")) == []


def test_q2284_disappearing_before_existence_check_typed_not_silent(tmp_path, monkeypatch):
    """A record listed but gone BEFORE the existence check must not silently
    yield a phantom/None row or crash with TypeError: either a typed
    diagnostic or a clean skip of that row with healthy neighbors intact."""
    import hx.work_record as work_record_mod
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    neighbor = event(tmp_path, "n1", record_id="wr_neighbor")
    neighbor["scope"] = dict(neighbor["scope"], task_id="Q-9999")
    store.record_event(neighbor)
    victim = q2284_path(tmp_path)
    real_exists = Path.exists

    def disappearing_exists(self):
        if self == victim:
            return False  # as if removed between listing and the existence check
        return real_exists(self)

    monkeypatch.setattr(Path, "exists", disappearing_exists)
    try:
        rows = list(store.iter_records("dev"))
    except (CorruptRecord, InvalidEvent):
        return  # typed diagnostic: correct
    except TypeError as exc:
        raise AssertionError(f"disappearing record surfaced as raw TypeError: {exc}")
    ids = [r["record_id"] for r in rows if r]
    assert None not in rows, "disappearing record silently yielded as a None row"
    assert "wr_neighbor" in ids, "healthy neighbor lost alongside disappearing record"


def test_q2284_disappearing_at_loader_is_typed_corruption(tmp_path, monkeypatch):
    """A record present at listing but gone at the loader read is a race the
    strict surface must type as corruption, not skip or false-empty."""
    import hx.work_record as work_record_mod
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    victim = q2284_path(tmp_path)
    real_loader = work_record_mod._load_json_strict

    def disappearing_loader(path):
        if str(path) == str(victim) and victim.exists():
            victim.unlink()  # faithfully simulate disappearance between listing and open
        return real_loader(path)

    monkeypatch.setattr(work_record_mod, "_load_json_strict", disappearing_loader)
    with pytest.raises(CorruptRecord):
        list(store.iter_records("dev"))


def test_q2284_strict_iteration_truncated_record_is_typed_corruption(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    victim = q2284_path(tmp_path)
    victim.write_text('{"incomplete":', encoding="utf-8")
    with pytest.raises(CorruptRecord):
        list(store.iter_records("dev"))


def test_q2284_policy_invalid_filename_characterization_bytes_preserved(tmp_path):
    """POLICY characterization: strict iteration may either skip or raise a
    typed diagnostic for a .json file whose name is not a safe record identity
    — the two surfaces currently disagree and the correct policy is a lead
    decision. Hard requirements either way: no raw TypeError, no false loss of
    healthy rows, rogue bytes never overwritten, and a concurrent valid write
    either succeeds or is safely refused."""
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    team_dir = tmp_path / "records" / "dev"
    rogue = team_dir / "not a record.json"
    rogue.write_text("{}", encoding="utf-8")
    rogue_bytes = rogue.read_bytes()
    observed = {}
    try:
        rows = list(store.iter_records("dev"))
        observed["iteration"] = "skip" if all(r and r.get("record_id") == "wr_test" for r in rows) else "other"
        assert all(r and r.get("record_id") == "wr_test" for r in rows), rows
    except (CorruptRecord, InvalidEvent) as exc:
        observed["iteration"] = f"typed:{type(exc).__name__}"
    except TypeError as exc:
        raise AssertionError(f"invalid filename surfaced as raw TypeError: {exc}")
    print(f"observed strict-iteration filename policy: {observed['iteration']}")
    assert rogue.read_bytes() == rogue_bytes
    # valid independent write alongside the rogue file: success or safe refusal
    try:
        store.record_event(event(tmp_path, record_id="wr_ok", event_id="ok1",
                                 scope=dict(scope(tmp_path), task_id="Q-9998")))
        written = (team_dir / "wr_ok.json").exists()
    except (InvalidEvent, CorruptRecord):
        written = "refused-safely"
    assert written in (True, "refused-safely")
    assert rogue.read_bytes() == rogue_bytes


# --- Area 6: ABA rebinding proof revocation (corrected) -----------------------

def test_q2284_aba_rebinding_revokes_old_active_proof(tmp_path):
    """A->B->A rebinding: proof accepted under the generation-1 binding must
    NOT carry to the generation-3 binding even though the tuple recurs.
    Verified active requires a fresh exact proof for the current binding."""
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    store.record_event(q2284_delivered_event(tmp_path, {"delivery_ref": "d-1"}))
    verified = store.record_event(event(
        tmp_path, "e3", "active_verified",
        payload={"proof": proof(tmp_path)},
    ))
    assert verified["execution_state"] == "active_verified"
    proof_b = proof(tmp_path, session="s2", address="w1:p3")
    rebound = store.record_event(event(
        tmp_path, "e4", "binding_replaced",
        evidence_refs={"rebind_ab": "rb-1"},
        payload={"proof": proof_b},
    ))
    assert rebound["execution_binding"]["session_id"] == "s2"
    assert rebound["execution_state"] != "active_verified"
    proof_a2 = proof(tmp_path)  # same tuple as the generation-1 binding
    rebound_a = store.record_event(event(
        tmp_path, "e5", "binding_replaced",
        evidence_refs={"rebind_ba": "rb-2"},
        payload={"proof": proof_a2},
    ))
    assert rebound_a["execution_binding"]["session_id"] == "s1"
    assert rebound_a["execution_state"] != "active_verified"
    projection = store.internal_projection(store.get("dev", "wr_test"))
    assert projection.get("active_proof") in (None, {}), (
        f"stale generation-1 proof inherited by generation-3 binding: {projection.get('active_proof')}"
    )


def test_q2284_aba_fresh_exact_proof_required_and_sufficient(tmp_path):
    """After A->B->A, a fresh explicit exact proof for the current binding is
    required — and suffices."""
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    store.record_event(q2284_delivered_event(tmp_path, {"delivery_ref": "d-1"}))
    store.record_event(event(tmp_path, "e3", "active_verified", payload={"proof": proof(tmp_path)}))
    proof_b = proof(tmp_path, session="s2", address="w1:p3")
    store.record_event(event(tmp_path, "e4", "binding_replaced",
                             evidence_refs={"rebind_ab": "rb-1"}, payload={"proof": proof_b}))
    store.record_event(event(tmp_path, "e5", "binding_replaced",
                             evidence_refs={"rebind_ba": "rb-2"}, payload={"proof": proof(tmp_path)}))
    assert store.get("dev", "wr_test")["execution_state"] != "active_verified"
    fresh = store.record_event(event(
        tmp_path, "e6", "active_verified",
        payload={"proof": proof(tmp_path)},
    ))
    assert fresh["execution_state"] == "active_verified"


def test_q2284_binding_change_rejects_stale_proof_accepts_fresh(tmp_path):
    """After a genuine A->B change, the old proof for A is mismatched and
    refused; only exact fresh proof for B verifies."""
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    store.record_event(q2284_delivered_event(tmp_path, {"delivery_ref": "d-1"}))
    store.record_event(event(tmp_path, "e3", "active_verified", payload={"proof": proof(tmp_path)}))
    proof_b = proof(tmp_path, session="s2", address="w1:p3")
    store.record_event(event(tmp_path, "e4", "binding_replaced",
                             evidence_refs={"rebind_ab": "rb-1"}, payload={"proof": proof_b}))
    with pytest.raises(InvalidEvent):
        store.record_event(event(tmp_path, "e5", "active_verified", payload={"proof": proof(tmp_path)}))
    verified = store.record_event(event(tmp_path, "e6", "active_verified", payload={"proof": proof_b}))
    assert verified["execution_state"] == "active_verified"


def test_q2284_control_same_tuple_replacement_retains_proof(tmp_path):
    """Positive control per Q-2244: replacing with the SAME tuple retains
    existing proof."""
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
    store.record_event(q2284_delivered_event(tmp_path, {"delivery_ref": "d-1"}))
    store.record_event(event(tmp_path, "e3", "active_verified", payload={"proof": proof(tmp_path)}))
    same = store.record_event(event(
        tmp_path, "e4", "binding_replaced",
        evidence_refs={"rebind_same": "rb-1"},
        payload={"proof": proof(tmp_path)},
    ))
    assert same["execution_state"] == "active_verified"
