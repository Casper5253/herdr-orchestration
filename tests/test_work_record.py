import copy
import json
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
        thread.join()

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
    active = event(tmp_path, "e2", "active_verified", payload={"proof": proof(tmp_path)})
    changed = store.record_event(active)
    assert changed["execution_state"] == "active_verified"
    assert changed["execution_binding"]["session_id"] == "s1"
    assert changed["binding_generation"] == 1

    wrong_task = event(tmp_path, "e3", "active_verified", payload={"proof": proof(tmp_path, task_id="other")})
    with pytest.raises(InvalidEvent):
        store.record_event(wrong_task)
    negative = event(tmp_path, "e4", "active_verified", payload={"proof": proof(tmp_path, positive=False)})
    with pytest.raises(InvalidEvent):
        store.record_event(negative)


def test_replacement_binding_does_not_inherit_active_proof(tmp_path):
    store = WorkRecordStore(tmp_path / "records")
    create(store, tmp_path)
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
    report = store.record_event(event(tmp_path, "e2", "report_accepted", evidence_refs={"report": "r1"}))
    assert report["execution_state"] == "reported"
    assert store.project(report)["closed"] is False

    closed = store.record_event(event(tmp_path, "e3", "assignment_closed", evidence_refs={"ledger": "rev-7"}))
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
        event(tmp_path, "e4", "report_accepted", evidence_refs={"report": "r1"}),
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
