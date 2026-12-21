"""Q-2286 relational foreign transport binding checks."""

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
    production_uncertain_receipt,
    receipt_for_attempt,
    write_events,
)
from test_q2269_notice_transitions import reset_host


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


def fresh_hex(excluded: set[str], start: int = 0) -> str:
    alphabet = "abcdef0123456789"
    for offset in range(len(alphabet)):
        candidate = alphabet[(start + offset) % len(alphabet)] * 32
        if candidate not in excluded:
            return candidate
    raise AssertionError("no fresh hex id")


def valid_foreign_pair(attempt: dict) -> tuple[dict, dict]:
    excluded = {attempt["id"], attempt["lifecycle"], attempt["notice"]}
    foreign_attempt = copy.deepcopy(attempt)
    foreign_attempt["id"] = fresh_hex(excluded, 0)
    excluded.add(foreign_attempt["id"])
    foreign_attempt["lifecycle"] = fresh_hex(excluded, 1)
    excluded.add(foreign_attempt["lifecycle"])
    foreign_attempt["notice"] = fresh_hex(excluded, 2)
    excluded.add(foreign_attempt["notice"])
    foreign_receipt = receipt_for_attempt(foreign_attempt, receipt_id=fresh_hex(excluded, 3))
    return foreign_attempt, foreign_receipt


def foreign_rows(hc, tmp_path) -> tuple[list[dict], dict, dict, dict]:
    rows, intent, attempt, _unsent = first_refused_rows(hc, tmp_path)
    foreign_attempt, foreign_receipt = valid_foreign_pair(attempt)
    rows.extend([foreign_attempt, foreign_receipt])
    return rows, intent, foreign_attempt, foreign_receipt


def assert_contradiction_holds(hc, tmp_path, rows: list[dict], capsys=None) -> None:
    write_rows(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()
    if capsys is not None:
        capsys.readouterr()
    assert_allocate_holds_same_and_cross(hc, tmp_path, before, 0)
    if capsys is not None:
        error = capsys.readouterr().err
        assert "Traceback" not in error
        assert "unhashable" not in error


@pytest.mark.parametrize("conflict", [
    "both-ids", "lifecycle-only", "notice-only", "team", "target", "text",
    "authority", "transport", "sender-team", "sender-name", "sender-role",
    "sender-address", "sender-created", "sender-pid", "sender-session",
    "recipient-team", "recipient-name", "recipient-role", "recipient-kind",
    "recipient-address", "recipient-session", "recipient-created", "recipient-pid",
    "recipient-turn-before", "recipient-status-before",
])
def test_q2286_foreign_receipt_binding_must_match_its_unique_attempt(hc, tmp_path, conflict, capsys):
    rows, _intent, foreign_attempt, foreign_receipt = foreign_rows(hc, tmp_path)
    if conflict == "both-ids":
        foreign_receipt["lifecycle"] = fresh_hex({foreign_attempt["lifecycle"]}, 4)
        foreign_receipt["notice"] = fresh_hex({foreign_attempt["notice"]}, 5)
    elif conflict == "lifecycle-only":
        foreign_receipt["lifecycle"] = fresh_hex({foreign_attempt["lifecycle"]}, 4)
    elif conflict == "notice-only":
        foreign_receipt["notice"] = fresh_hex({foreign_attempt["notice"]}, 5)
    elif conflict == "team":
        foreign_receipt["team"] = "ops"
    elif conflict == "target":
        foreign_receipt["target"] = "sol1" if foreign_attempt["target"] != "sol1" else "sol2"
    elif conflict == "text":
        foreign_receipt["text"] = foreign_receipt["text"] + " changed"
    elif conflict == "sender-pid":
        foreign_receipt["sender_pid"] += 1
    elif conflict == "sender-session":
        foreign_receipt["sender_session"] = "session-replaced"
    elif conflict == "recipient-address":
        foreign_receipt["recipient_address"] = "t99"
    elif conflict == "recipient-created":
        foreign_receipt["recipient_created_ms"] += 1
    elif conflict == "recipient-kind":
        foreign_receipt["recipient_kind"] = "opencode"
    elif conflict == "recipient-turn-before":
        foreign_receipt["recipient_turn_before"] -= 1
    elif conflict == "recipient-status-before":
        foreign_receipt["recipient_status_before"] = "done" if foreign_attempt["recipient_status_before"] == "idle" else "idle"
    else:
        field = conflict.replace("-", "_")
        if field.endswith("_created"):
            field += "_ms"
        value = foreign_receipt[field]
        foreign_receipt[field] = value + 1 if isinstance(value, int) else f"{value} changed"

    assert_contradiction_holds(hc, tmp_path, rows, capsys)


@pytest.mark.parametrize("order", ["receipt-before-attempt", "duplicate-before", "duplicate-after"])
def test_q2286_foreign_pair_requires_causal_unique_attempt_order(hc, tmp_path, order, capsys):
    rows, _intent, foreign_attempt, foreign_receipt = foreign_rows(hc, tmp_path)
    rows.remove(foreign_attempt)
    rows.remove(foreign_receipt)
    if order == "receipt-before-attempt":
        rows.extend([foreign_receipt, foreign_attempt])
    elif order == "duplicate-before":
        rows.extend([copy.deepcopy(foreign_attempt), foreign_attempt, foreign_receipt])
    else:
        rows.extend([foreign_attempt, foreign_receipt, copy.deepcopy(foreign_attempt)])

    assert_contradiction_holds(hc, tmp_path, rows, capsys)


@pytest.mark.parametrize("conflicting_position", ["first", "second"])
def test_q2286_one_matching_one_conflicting_duplicate_attempt_holds(hc, tmp_path, conflicting_position, capsys):
    rows, _intent, foreign_attempt, foreign_receipt = foreign_rows(hc, tmp_path)
    rows.remove(foreign_attempt)
    rows.remove(foreign_receipt)
    conflicting = copy.deepcopy(foreign_attempt)
    conflicting["lifecycle"] = fresh_hex({foreign_attempt["lifecycle"]}, 7)
    pair = [conflicting, foreign_attempt] if conflicting_position == "first" else [foreign_attempt, conflicting]
    rows.extend([pair[0], foreign_receipt, pair[1]])
    assert_contradiction_holds(hc, tmp_path, rows, capsys)


@pytest.mark.parametrize("duplication", ["second-receipt", "same-receipt-id", "receipt-id-is-attempt-id"])
def test_q2286_duplicate_foreign_receipt_reference_or_identity_holds(hc, tmp_path, duplication, capsys):
    rows, _intent, foreign_attempt, foreign_receipt = foreign_rows(hc, tmp_path)
    if duplication == "second-receipt":
        second = copy.deepcopy(foreign_receipt)
        second["id"] = fresh_hex({foreign_receipt["id"], foreign_attempt["id"]}, 6)
        rows.append(second)
    elif duplication == "same-receipt-id":
        rows.append(copy.deepcopy(foreign_receipt))
    else:
        foreign_receipt["id"] = foreign_attempt["id"]

    assert_contradiction_holds(hc, tmp_path, rows, capsys)


@pytest.mark.parametrize("which", ["attempt-row", "receipt-row"])
@pytest.mark.parametrize("field,mode", [
    ("lifecycle", "missing"), ("lifecycle", "null"), ("lifecycle", "malformed"),
    ("notice", "missing"), ("notice", "null"), ("notice", "malformed"),
    ("attempt", "missing"), ("attempt", "null"), ("attempt", "malformed"),
])
def test_q2286_missing_null_or_malformed_foreign_binding_holds(hc, tmp_path, which, field, mode, capsys):
    rows, _intent, foreign_attempt, foreign_receipt = foreign_rows(hc, tmp_path)
    row = foreign_attempt if which == "attempt-row" and field != "attempt" else foreign_receipt
    if mode == "missing":
        row.pop(field, None)
    elif mode == "null":
        row[field] = None
    elif field == "attempt":
        row[field] = []
    else:
        row[field] = "not-lowercase-hex"

    assert_contradiction_holds(hc, tmp_path, rows, capsys)


@pytest.mark.parametrize("conflict", ["lifecycle", "participant", "forward", "duplicate-reference", "reused-id"])
def test_q2286_explicit_proof_uses_same_foreign_binding_authority(hc, tmp_path, capsys, conflict):
    intent, exact_receipt = production_uncertain_receipt(hc, tmp_path)
    rows = events(tmp_path)
    attempt = next(row for row in rows if row["action"] == "allocate-transport-attempt")
    foreign_attempt, foreign_receipt = valid_foreign_pair(attempt)
    if conflict == "lifecycle":
        foreign_receipt["lifecycle"] = fresh_hex({foreign_attempt["lifecycle"]}, 4)
    elif conflict == "participant":
        foreign_receipt["recipient_pid"] += 1
    if conflict == "forward":
        rows.extend([foreign_receipt, foreign_attempt])
    else:
        rows.extend([foreign_attempt, foreign_receipt])
    if conflict == "duplicate-reference":
        second = copy.deepcopy(foreign_receipt)
        second["id"] = fresh_hex({foreign_receipt["id"], foreign_attempt["id"]}, 6)
        rows.append(second)
    elif conflict == "reused-id":
        foreign_receipt["id"] = foreign_attempt["id"]
    write_rows(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()
    transport_before = list(hc.transport)
    capsys.readouterr()

    assert allocate_cli_proof(intent["id"]) == 1
    error = capsys.readouterr().err
    assert "Traceback" not in error
    assert events_path(tmp_path).read_bytes() == before
    assert hc.transport == transport_before
    assert hc.keys == []


@pytest.mark.parametrize("advancement", ["same", "backward"])
def test_q2286_foreign_receipt_requires_positive_turn_advancement(hc, tmp_path, advancement, capsys):
    rows, _intent, _foreign_attempt, foreign_receipt = foreign_rows(hc, tmp_path)
    foreign_receipt["recipient_turn_after"] = (
        foreign_receipt["recipient_turn_before"] if advancement == "same"
        else foreign_receipt["recipient_turn_before"] - 1
    )
    assert_contradiction_holds(hc, tmp_path, rows, capsys)


def test_q2286_valid_foreign_pair_and_historical_pair_controls(hc, tmp_path):
    rows, _intent, foreign_attempt, foreign_receipt = foreign_rows(hc, tmp_path)
    write_rows(tmp_path, rows)
    reset_host(hc)
    assert allocate_cli() == 0
    assert len(hc.transport) == 1

    write_rows(tmp_path, [])
    reset_host(hc)
    rows, _intent, foreign_attempt, foreign_receipt = foreign_rows(hc, tmp_path)
    rows.remove(foreign_attempt)
    rows.remove(foreign_receipt)
    rows = [foreign_attempt, foreign_receipt] + rows
    write_rows(tmp_path, rows)
    reset_host(hc)
    assert allocate_cli() == 0
    assert len(hc.transport) == 1

    write_rows(tmp_path, [])
    reset_host(hc)
    rows, _intent, foreign_attempt, foreign_receipt = foreign_rows(hc, tmp_path)
    rows.remove(foreign_attempt)
    rows.remove(foreign_receipt)
    rows = [foreign_attempt] + rows + [foreign_receipt]
    write_rows(tmp_path, rows)
    reset_host(hc)
    assert allocate_cli() == 0
    assert len(hc.transport) == 1
