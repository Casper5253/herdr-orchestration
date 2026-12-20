"""Q-2282 adversarial correction cases for shared allocation notice authority."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from hx import host
from hx.__main__ import main

from test_q2155_allocate_advisory import (
    AllocateHc,
    allocate_cli,
    allocate_cli_proof,
    assert_allocate_holds_same_and_cross,
    events,
    events_path,
    first_refused_rows,
    member,
    mutate_field,
    other_hex,
    production_uncertain_receipt,
    receipt_for_attempt,
    write_events,
    TERMINALS,
)
from test_q2269_notice_transitions import oracle_state, reset_host


def write_rows(tmp_path: Path, rows: list[dict]) -> None:
    events_path(tmp_path).parent.mkdir(parents=True, exist_ok=True)
    write_events(tmp_path, rows)


@pytest.fixture
def hc(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AllocateHc:
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_LEDGER_PATH", str(tmp_path / ".hx" / "ledger.json"))
    monkeypatch.setenv("HX_LEASES_PATH", str(tmp_path / "leases.json"))
    monkeypatch.setenv("HX_LEASES_LOCK_PATH", str(tmp_path / "leases.lock"))
    monkeypatch.setenv("HX_LOCK_PATH", str(tmp_path / ".hx" / "ledger.lock"))
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    fake = AllocateHc()
    fake.tmp_path = tmp_path
    monkeypatch.setattr(host, "detect", lambda: fake)
    return fake


def foreign_ids(row: dict) -> None:
    mutate_field(row, "lifecycle", "wrong")
    mutate_field(row, "notice", "wrong")


@pytest.mark.parametrize("placement", ["before-unsent", "after-unsent", "before-attempt"])
def test_q2282_foreign_claimed_receipt_referencing_current_attempt_holds(hc, tmp_path, placement):
    rows, intent, attempt, unsent = first_refused_rows(hc, tmp_path)
    receipt = receipt_for_attempt(attempt, receipt_id="c" * 32)
    foreign_ids(receipt)
    if placement == "before-attempt":
        rows.insert(rows.index(attempt), receipt)
    else:
        rows.insert(rows.index(unsent) + (0 if placement == "before-unsent" else 1), receipt)
    write_rows(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()

    assert_allocate_holds_same_and_cross(hc, tmp_path, before, 0)
    assert allocate_cli_proof(intent["id"]) == 1
    assert events_path(tmp_path).read_bytes() == before
    assert hc.keys == []


def test_q2282_explicit_proof_rejects_foreign_claimed_receipt_referencing_current_attempt(hc, tmp_path):
    intent, exact_receipt = production_uncertain_receipt(hc, tmp_path)
    rows = events(tmp_path)
    attempt = next(row for row in rows if row["action"] == "allocate-transport-attempt")
    contradictory = receipt_for_attempt(attempt, receipt_id="c" * 32)
    foreign_ids(contradictory)
    rows.append(contradictory)
    write_rows(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()
    transport_before = list(hc.transport)

    assert allocate_cli_proof(intent["id"]) == 1
    assert events_path(tmp_path).read_bytes() == before
    assert hc.transport == transport_before
    assert hc.keys == []
    assert sum(row["action"] == "allocate-notice-delivered" for row in events(tmp_path)) == 0


def test_q2282_foreign_receipt_for_distinct_foreign_attempt_remains_unrelated(hc, tmp_path):
    rows, _intent, attempt, _unsent = first_refused_rows(hc, tmp_path)
    foreign_attempt = copy.deepcopy(attempt)
    foreign_attempt["id"] = other_hex(attempt["id"])
    foreign_ids(foreign_attempt)
    foreign_receipt = receipt_for_attempt(foreign_attempt, receipt_id="d" * 32)
    rows.extend([foreign_attempt, foreign_receipt])
    write_rows(tmp_path, rows)
    reset_host(hc)

    assert allocate_cli() == 0
    assert len(hc.transport) == 1
    assert sum(row["action"] == "allocate-notice-delivered" for row in events(tmp_path)) == 1


def test_q2282_foreign_receipt_without_matching_foreign_attempt_is_not_demonstrably_unrelated(hc, tmp_path):
    rows, _intent, attempt, _unsent = first_refused_rows(hc, tmp_path)
    receipt = receipt_for_attempt(attempt, receipt_id="c" * 32)
    foreign_ids(receipt)
    receipt["attempt"] = "7" * 32 if attempt["id"] != "7" * 32 else "6" * 32
    rows.append(receipt)
    write_rows(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()

    assert_allocate_holds_same_and_cross(hc, tmp_path, before, 0)


def assert_controlled_no_mutation(hc, tmp_path, before: bytes, transport_count: int, capsys, intent_id: str) -> None:
    capsys.readouterr()
    assert allocate_cli() == 1
    same_error = capsys.readouterr().err
    assert "Traceback" not in same_error
    assert "unhashable" not in same_error
    assert "allocation" in same_error or "notice" in same_error or "flying-seat" in same_error
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == transport_count
    assert main(["fly", "allocate", "pod1"]) == 1
    cross_error = capsys.readouterr().err
    assert "Traceback" not in cross_error
    assert "unhashable" not in cross_error
    assert events_path(tmp_path).read_bytes() == before
    assert allocate_cli_proof(intent_id) == 1
    assert events_path(tmp_path).read_bytes() == before
    assert hc.keys == []


MALFORMED_VALUES = [[], {}, True, None, "bogus"]
MISSING = object()


@pytest.mark.parametrize("value", MALFORMED_VALUES + [MISSING])
def test_q2282_attempt_status_field_types_are_controlled_domain_failures(hc, tmp_path, value, capsys):
    intent, _receipt = production_uncertain_receipt(hc, tmp_path)
    rows = events(tmp_path)
    attempt = next(row for row in rows if row["action"] == "allocate-transport-attempt")
    if value is MISSING:
        attempt.pop("recipient_status_before", None)
    else:
        attempt["recipient_status_before"] = value
    write_rows(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()

    assert_controlled_no_mutation(hc, tmp_path, before, 1, capsys, intent["id"])


@pytest.mark.parametrize("field", ["recipient_status_before", "recipient_status_after"])
@pytest.mark.parametrize("value", MALFORMED_VALUES + [MISSING])
def test_q2282_receipt_status_field_types_are_controlled_domain_failures(hc, tmp_path, field, value, capsys):
    intent, _receipt = production_uncertain_receipt(hc, tmp_path)
    rows = events(tmp_path)
    receipt = next(row for row in rows if row["action"] == "allocate-transport-receipt")
    if value is MISSING:
        receipt.pop(field, None)
    else:
        receipt[field] = value
    write_rows(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()

    assert_controlled_no_mutation(hc, tmp_path, before, 1, capsys, intent["id"])


@pytest.mark.parametrize("value", MALFORMED_VALUES + [MISSING])
def test_q2282_foreign_receipt_attempt_reference_type_is_not_silently_ignored(hc, tmp_path, value):
    rows, _intent, attempt, _unsent = first_refused_rows(hc, tmp_path)
    receipt = receipt_for_attempt(attempt, receipt_id="c" * 32)
    foreign_ids(receipt)
    if value is MISSING:
        receipt.pop("attempt", None)
    else:
        receipt["attempt"] = value
    rows.append(receipt)
    write_rows(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()

    assert_allocate_holds_same_and_cross(hc, tmp_path, before, 0)


@pytest.mark.parametrize("field", ["action", "pod"])
@pytest.mark.parametrize("value", MALFORMED_VALUES + [MISSING])
def test_q2282_event_action_and_allocation_pod_types_are_controlled(hc, tmp_path, field, value, capsys):
    rows, _intent, _attempt, _unsent = first_refused_rows(hc, tmp_path)
    row = rows[0] if field in {"action", "pod"} else None
    if value is MISSING:
        row.pop(field, None)
    else:
        row[field] = value
    write_rows(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()
    capsys.readouterr()

    assert allocate_cli() == 1
    error = capsys.readouterr().err
    assert "Traceback" not in error
    assert "unhashable" not in error
    assert "invalid flying-seat" in error
    assert events_path(tmp_path).read_bytes() == before
    assert hc.transport == []
    assert hc.keys == []


@pytest.mark.parametrize("collision", ["receipt-reference", "attempt-id"])
def test_q2282_historical_identity_collision_with_current_attempt_holds(hc, tmp_path, collision):
    rows, _intent, attempt, _unsent = first_refused_rows(hc, tmp_path)
    if collision == "receipt-reference":
        row = receipt_for_attempt(attempt, receipt_id="c" * 32)
        foreign_ids(row)
    else:
        row = copy.deepcopy(attempt)
        foreign_ids(row)
    rows.insert(0, row)
    write_rows(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()

    assert_allocate_holds_same_and_cross(hc, tmp_path, before, 0)


def test_q2282_seeded_compounded_foreign_reference_mutations_hold(hc, tmp_path):
    placements = ["before-unsent", "after-unsent", "before-attempt"]
    extras = ["duplicate", "reorder-forward", "delete-unsent", "null-sender-pid", "list-attempt-reference"]
    for seed in range(228200, 228204):
        write_rows(tmp_path, [])
        reset_host(hc)
        rows, _intent, attempt, unsent = first_refused_rows(hc, tmp_path)
        receipt = receipt_for_attempt(attempt, receipt_id="c" * 32)
        foreign_ids(receipt)
        placement = placements[seed % len(placements)]
        if placement == "before-attempt":
            rows.insert(rows.index(attempt), receipt)
        else:
            rows.insert(rows.index(unsent) + (0 if placement == "before-unsent" else 1), receipt)
        extra = extras[(seed * 7 + 3) % len(extras)]
        if extra == "duplicate":
            rows.append(copy.deepcopy(receipt))
        elif extra == "reorder-forward":
            rows.remove(receipt)
            rows.insert(rows.index(attempt), receipt)
        elif extra == "delete-unsent":
            rows.remove(unsent)
        elif extra == "null-sender-pid":
            receipt["sender_pid"] = None
        elif extra == "list-attempt-reference":
            receipt["attempt"] = []
        assert oracle_state(rows) == "hold", (seed, placement, extra)
        write_rows(tmp_path, rows)
        before = events_path(tmp_path).read_bytes()
        reset_host(hc)
        assert allocate_cli() == 1, (seed, placement, extra)
        assert events_path(tmp_path).read_bytes() == before
        assert hc.transport == []
        assert main(["fly", "allocate", "pod1"]) == 1
        assert events_path(tmp_path).read_bytes() == before
        assert hc.keys == []
