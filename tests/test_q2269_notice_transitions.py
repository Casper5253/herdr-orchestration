"""Q-2269 generated allocation-notice transition oracle.

The oracle in this file is deliberately small and declarative.  It reasons over
the durable action sequence and does not call the production reducer.
"""

from __future__ import annotations

import copy
import json
import random
from pathlib import Path

import pytest

from hx import fly, host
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


def test_q2269_unsent_between_receipt_attempt_and_receipt_invalidates_terminal_done(hc, tmp_path):
    intent, receipt = production_uncertain_receipt(hc, tmp_path)
    rows = events(tmp_path)
    receipt_index = next(index for index, row in enumerate(rows) if row["action"] == "allocate-transport-receipt")
    unsent = {
        "at": "synthetic", "action": "allocate-notice-unsent",
        "lifecycle": intent["lifecycle"], "notice": intent["id"],
        "reason": "positive no-transport outcome after the receipt attempt",
    }
    rows.insert(receipt_index, unsent)
    rows.append(dict(unsent, action="allocate-notice-delivered", reason="forged terminal outcome"))
    write_rows(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()

    assert_allocate_holds_same_and_cross(hc, tmp_path, before, 1)
    assert allocate_cli_proof(intent["id"]) == 1
    assert events_path(tmp_path).read_bytes() == before


@pytest.mark.parametrize("mode", ["absent", "null", "wrong"])
def test_q2269_intent_only_with_bad_lifecycle_is_not_legacy_unnotified(hc, tmp_path, mode):
    hc.members["dev-sol2"]["status"] = "working"
    assert allocate_cli() == 1
    rows = [row for row in events(tmp_path) if row["action"] != "allocate-notice-unsent"]
    intent = next(row for row in rows if row["action"] == "allocate-notice-intent")
    mutate_field(intent, "lifecycle", mode)
    write_rows(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()
    hc.members["dev-sol2"]["status"] = "idle"

    assert_allocate_holds_same_and_cross(hc, tmp_path, before, 0)


@pytest.mark.parametrize("mode", ["absent", "null", "wrong"])
def test_q2269_intent_and_transport_with_bad_lifecycle_are_not_legacy_unnotified(hc, tmp_path, mode):
    intent, _receipt = production_uncertain_receipt(hc, tmp_path)
    rows = events(tmp_path)
    mutate_field(intent, "lifecycle", mode)
    for row in rows:
        if row["action"] in {"allocate-transport-attempt", "allocate-transport-receipt"}:
            mutate_field(row, "lifecycle", mode)
    write_rows(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()

    assert_allocate_holds_same_and_cross(hc, tmp_path, before, 1)


def test_q2269_modern_allocation_missing_id_is_not_q2013_positive_history(hc, tmp_path):
    hc.members["dev-sol2"]["status"] = "working"
    assert allocate_cli() == 1
    rows = events(tmp_path)
    allocation = next(row for row in rows if row["action"] == "allocate")
    allocation.pop("id", None)
    # A modern allocation carries modern session/generation fields, so a missing
    # lifecycle id is malformed modern evidence rather than Q-2013 history.
    assert "by_created_ms" in allocation and "by_session" in allocation
    write_rows(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()
    hc.members["dev-sol2"]["status"] = "idle"

    assert_allocate_holds_same_and_cross(hc, tmp_path, before, 0)


def test_q2269_q2013_no_id_allocation_positive_control(hc, tmp_path):
    allocation = {
        "at": "synthetic", "action": "allocate", "by": "dev-lead",
        "by_terminal": TERMINALS["lead"], "by_session": "session-lead",
        "by_role": "lead", "pod": "pod2",
    }
    write_rows(tmp_path, [allocation])
    assert allocate_cli() == 0
    assert hc.transport == []
    assert events(tmp_path) == [allocation]


@pytest.mark.parametrize("lifecycle", ["not-hex", "", None])
def test_q2269_invalid_modern_allocation_id_is_controlled_uncertainty(hc, tmp_path, lifecycle):
    hc.members["dev-sol2"]["status"] = "working"
    assert allocate_cli() == 1
    rows = events(tmp_path)
    allocation = next(row for row in rows if row["action"] == "allocate")
    if lifecycle is None:
        allocation.pop("id", None)
    else:
        allocation["id"] = lifecycle
    write_rows(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()
    hc.members["dev-sol2"]["status"] = "idle"

    assert_allocate_holds_same_and_cross(hc, tmp_path, before, 0)


def test_q2269_authority_has_one_typed_result_shape(hc, tmp_path):
    production_uncertain_receipt(hc, tmp_path)
    lifecycle = next(row for row in events(tmp_path) if row["action"] == "allocate")["id"]
    authority = fly._allocate_notice_authority(events(tmp_path), lifecycle)
    assert hasattr(authority, "state")
    assert hasattr(authority, "error")
    assert hasattr(authority, "intent")
    assert hasattr(authority, "rows")
    allocation_authority = fly._allocate_allocation_authority(events(tmp_path), "not-hex")
    assert allocation_authority.state == "uncertain"
    assert allocation_authority.error == "allocation notice lifecycle is invalid"
    assert allocation_authority.intent is None


def test_q2269_seeded_receipt_proof_paths_cover_exact_stale_malformed_conflicting_and_absent(hc, tmp_path):
    modes = ["exact", "absent", "stale", "malformed", "conflicting", "wrong-notice"]
    counts = {mode: 0 for mode in modes}
    for seed in range(226910, 226912):
        shuffled = list(modes)
        random.Random(seed).shuffle(shuffled)
        for mode in shuffled:
            write_rows(tmp_path, [])
            reset_host(hc)
            intent, receipt = production_uncertain_receipt(hc, tmp_path)
            rows = events(tmp_path)
            proof_notice = intent["id"]
            if mode == "absent":
                rows = [row for row in rows if row["action"] != "allocate-transport-receipt"]
            elif mode == "stale":
                rows.append({"at": "synthetic", "action": "claim", "id": "f" * 32,
                             "by": "dev-sol2", "holder": "dev-sol2", "task": "Q-2269",
                             "terminal": TERMINALS["sol2"], "session": "session-sol2"})
            elif mode == "malformed":
                next(row for row in rows if row["action"] == "allocate-transport-receipt").pop("sender_pid")
            elif mode == "conflicting":
                rows.append({"at": "synthetic", "action": "allocate-notice-uncertain",
                             "lifecycle": intent["lifecycle"], "notice": intent["id"],
                             "reason": "terminal conflict"})
            elif mode == "wrong-notice":
                proof_notice = other_hex(intent["id"])
            write_rows(tmp_path, rows)
            before = events_path(tmp_path).read_bytes()
            transport_before = list(hc.transport)
            rc = allocate_cli_proof(proof_notice)
            if mode == "exact":
                assert rc == 0
                assert actions_count(tmp_path, "allocate-notice-delivered") == 1
                assert events_path(tmp_path).read_bytes() != before
                assert allocate_cli_proof(proof_notice) == 0
                assert actions_count(tmp_path, "allocate-notice-delivered") == 1
            else:
                assert rc == 1, (seed, mode)
                assert events_path(tmp_path).read_bytes() == before
                assert actions_count(tmp_path, "allocate-notice-delivered") == 0
            assert hc.transport == transport_before
            assert hc.keys == []
            counts[mode] += 1
    assert counts == {mode: 2 for mode in modes}


def actions_count(tmp_path: Path, action: str) -> int:
    return sum(row["action"] == action for row in events(tmp_path))


def test_q2269_legacy_intent_without_team_can_use_positive_no_transport_retry(hc, tmp_path):
    hc.members["dev-sol2"]["status"] = "working"
    assert allocate_cli() == 1
    rows = events(tmp_path)
    intent = next(row for row in rows if row["action"] == "allocate-notice-intent")
    intent.pop("team", None)
    intent.pop("by_role", None)
    next(row for row in rows if row["action"] == "allocate-notice-unsent").pop("notice", None)
    write_rows(tmp_path, rows)
    hc.members["dev-sol2"]["status"] = "idle"

    assert allocate_cli() == 0
    assert len(hc.transport) == 1
    assert actions_count(tmp_path, "allocate-notice-delivered") == 1


def test_q2269_null_intent_team_is_malformed_modern_and_holds(hc, tmp_path):
    hc.members["dev-sol2"]["status"] = "working"
    assert allocate_cli() == 1
    rows = events(tmp_path)
    intent = next(row for row in rows if row["action"] == "allocate-notice-intent")
    intent["team"] = None
    write_rows(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()
    hc.members["dev-sol2"]["status"] = "idle"

    assert_allocate_holds_same_and_cross(hc, tmp_path, before, 0)


def test_q2269_legacy_intent_retry_receipt_crash_recovers_with_exact_team_context(hc, tmp_path):
    hc.members["dev-sol2"]["status"] = "working"
    assert allocate_cli() == 1
    rows = events(tmp_path)
    intent = next(row for row in rows if row["action"] == "allocate-notice-intent")
    intent.pop("team", None)
    intent.pop("by_role", None)
    next(row for row in rows if row["action"] == "allocate-notice-unsent").pop("notice", None)
    write_rows(tmp_path, rows)
    hc.members["dev-sol2"]["status"] = "idle"
    assert allocate_cli() == 0
    rows = events(tmp_path)
    write_rows(tmp_path, [row for row in rows if row["action"] != "allocate-notice-delivered"])
    before = events_path(tmp_path).read_bytes()
    transport_before = list(hc.transport)

    assert allocate_cli_proof(intent["id"]) == 0
    assert actions_count(tmp_path, "allocate-notice-delivered") == 1
    assert hc.transport == transport_before
    assert hc.keys == []
    assert events_path(tmp_path).read_bytes() != before


@pytest.mark.parametrize("field", ["team", "by_role"])
def test_q2269_asymmetric_missing_legacy_identity_schema_holds(hc, tmp_path, field):
    hc.members["dev-sol2"]["status"] = "working"
    assert allocate_cli() == 1
    rows = events(tmp_path)
    intent = next(row for row in rows if row["action"] == "allocate-notice-intent")
    intent.pop(field, None)
    write_rows(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()
    hc.members["dev-sol2"]["status"] = "idle"

    assert_allocate_holds_same_and_cross(hc, tmp_path, before, 0)


# ---- Independent declarative oracle and seeded sequence coverage ----

ORACLE_TRANSITIONS = {
    "intended": {"attempt": "attempted", "unsent": "retryable", "delivered": "done", "uncertain": "hold"},
    "retryable": {"attempt": "attempted", "unsent": "retryable", "delivered": "done", "uncertain": "hold"},
    "attempted": {"receipt": "received", "unsent": "retryable", "uncertain": "hold"},
    "received": {"delivered": "done", "uncertain": "hold"},
}
EVIDENCE = {
    "allocate-transport-attempt": "attempt",
    "allocate-transport-receipt": "receipt",
    "allocate-notice-unsent": "unsent",
    "allocate-notice-delivered": "delivered",
    "allocate-notice-uncertain": "uncertain",
}


def oracle_state(rows: list[dict]) -> str:
    """Small independent sequence oracle: start after one validated allocation.

    It intentionally uses only action order and exact lifecycle/notice equality.
    Foreign rows with two positive foreign bindings are ignored as unrelated;
    one-sided or missing bindings are contradictions.
    """
    if not rows:
        return "empty"
    allocations = [row for row in rows if row["action"] == "allocate"]
    if len(allocations) != 1 or not isinstance(allocations[0].get("id"), str) or len(allocations[0]["id"]) != 32:
        return "hold"
    lifecycle = allocations[0]["id"]
    intents = [row for row in rows if row["action"] == "allocate-notice-intent"]
    exact = [row for row in intents if row.get("lifecycle") == lifecycle]
    if len(exact) != 1:
        return "hold" if intents or any(row["action"] in EVIDENCE or row["action"] in {"claim", "release"} for row in rows) else "unnotified"
    intent = exact[0]
    notice = intent.get("id")
    if rows.index(intent) < rows.index(allocations[0]) or len(intents) != 1:
        return "hold"
    if any(row["action"] in EVIDENCE or row["action"] in {"allocate", "claim", "release"}
           for row in rows[rows.index(allocations[0]) + 1:rows.index(intent)]):
        return "hold"
    allocation = allocations[0]
    pod = str(allocation.get("pod") or "")
    expected_target = f"sol{pod[-1]}" if pod in {"pod1", "pod2"} else ""
    if (intent.get("target") != expected_target
            or intent.get("text") != f"ALLOCATE opencode {pod}"
            or any(intent.get(field) != allocation.get(field) for field in
                   ("by", "by_terminal", "by_session", "by_created_ms", "by_pid"))):
        return "hold"

    def positive_identity(row: dict, prefix: str) -> bool:
        return bool(
            isinstance(row.get(f"{prefix}_address"), str) and row.get(f"{prefix}_address", "").strip()
            and isinstance(row.get(f"{prefix}_session"), str) and row.get(f"{prefix}_session", "").strip()
            and type(row.get(f"{prefix}_created_ms")) is int and row.get(f"{prefix}_created_ms") > 0
            and type(row.get(f"{prefix}_pid")) is int and row.get(f"{prefix}_pid") > 0
        )

    def same_identity(first: dict, second: dict, prefix: str) -> bool:
        return all(first.get(f"{prefix}_{field}") == second.get(f"{prefix}_{field}")
                   for field in ("team", "name", "role", "address", "session", "created_ms", "pid"))

    def hex32(value) -> bool:
        return isinstance(value, str) and len(value) == 32

    def local_transport_wellformed(row: dict, receipt: bool) -> bool:
        if not hex32(row.get("id")) or not hex32(row.get("lifecycle")) or not hex32(row.get("notice")):
            return False
        string_fields = ("team", "target", "text", "sender_team", "sender_name", "sender_role",
                         "recipient_team", "recipient_name", "recipient_role", "recipient_kind")
        if any(not isinstance(row.get(field), str) or not row.get(field) for field in string_fields):
            return False
        if not positive_identity(row, "sender") or not positive_identity(row, "recipient"):
            return False
        if type(row.get("recipient_turn_before")) is not int or row.get("recipient_turn_before") < 0:
            return False
        if type(row.get("recipient_status_before")) is not str or row.get("recipient_status_before") not in {"idle", "done"}:
            return False
        if receipt:
            if type(row.get("recipient_turn_after")) is not int or row.get("recipient_turn_after") <= row.get("recipient_turn_before"):
                return False
            if type(row.get("recipient_status_after")) is not str or not row.get("recipient_status_after"):
                return False
            if not hex32(row.get("attempt")):
                return False
        return True

    def highlevel_foreign(row: dict) -> bool:
        return (hex32(row.get("lifecycle")) and row.get("lifecycle") != lifecycle
                and hex32(row.get("notice")) and row.get("notice") != notice)

    linked_attempt_ids = set()
    for row in rows:
        if row["action"] == "allocate-transport-attempt":
            strictly_foreign = highlevel_foreign(row) and local_transport_wellformed(row, receipt=False)
            if not strictly_foreign and hex32(row.get("id")):
                linked_attempt_ids.add(row.get("id"))

    def count_transport_identity(identity) -> int:
        return sum(1 for row in rows
                   if row["action"] in {"allocate-transport-attempt", "allocate-transport-receipt"}
                   and row.get("id") == identity)

    def count_receipt_reference(reference) -> int:
        return sum(1 for row in rows
                   if row["action"] == "allocate-transport-receipt"
                   and row.get("attempt") == reference)

    def count_action_identity(action: str, identity) -> int:
        return sum(1 for row in rows if row["action"] == action and row.get("id") == identity)

    def independent_foreign_pair(receipt: dict, receipt_index: int) -> bool:
        """Declaratively decide whether a receipt has one exact earlier foreign attempt."""
        if not (highlevel_foreign(receipt) and local_transport_wellformed(receipt, receipt=True)):
            return False
        reference = receipt.get("attempt")
        matches = [(index, row) for index, row in enumerate(rows)
                   if row["action"] == "allocate-transport-attempt" and row.get("id") == reference]
        if len(matches) != 1 or count_receipt_reference(reference) != 1:
            return False
        attempt_index, attempt = matches[0]
        if not attempt_index < receipt_index:
            return False
        if not (highlevel_foreign(attempt) and local_transport_wellformed(attempt, receipt=False)):
            return False
        if count_transport_identity(reference) != 1 or count_transport_identity(receipt.get("id")) != 1:
            return False
        pair_fields = ("lifecycle", "notice", "team", "target", "text", "authority", "transport")
        if any(attempt.get(field) != receipt.get(field) for field in pair_fields):
            return False
        if (attempt.get("recipient_turn_before") != receipt.get("recipient_turn_before")
                or attempt.get("recipient_status_before") != receipt.get("recipient_status_before")
                or attempt.get("recipient_kind") != receipt.get("recipient_kind")):
            return False
        return (same_identity(attempt, receipt, "sender")
                and same_identity(attempt, receipt, "recipient"))

    state = "intended"
    attempts = 0
    attempt_ids = set()
    last_attempt = None
    legacy_null_unsents = 0
    for row_index, row in enumerate(rows[rows.index(intent) + 1:], start=rows.index(intent) + 1):
        action = row["action"]
        if action in {"allocate", "claim", "release"}:
            if state != "done":
                return "hold"
            continue
        if action not in EVIDENCE:
            continue
        row_lifecycle = row.get("lifecycle")
        row_notice = row.get("notice")
        foreign = highlevel_foreign(row) and local_transport_wellformed(
            row, receipt=action == "allocate-transport-receipt")
        if foreign and action == "allocate-transport-receipt":
            if row.get("attempt") in linked_attempt_ids or not independent_foreign_pair(row, row_index):
                foreign = False
        if foreign:
            continue
        legacy_null_unsent = action == "allocate-notice-unsent" and row_notice is None and attempts == 0
        if legacy_null_unsent:
            legacy_null_unsents += 1
            if legacy_null_unsents != 1:
                return "hold"
        if row_lifecycle != lifecycle or (row_notice != notice and not legacy_null_unsent):
            return "hold"
        kind = EVIDENCE[action]
        if kind in {"attempt", "receipt"}:
            turn_before = row.get("recipient_turn_before")
            if (not hex32(row.get("id")) or type(turn_before) is not int or turn_before < 0
                    or type(row.get("recipient_status_before")) is not str
                    or row.get("recipient_status_before") not in {"idle", "done"}):
                return "hold"
            if kind == "receipt":
                turn_after = row.get("recipient_turn_after")
                if (type(turn_after) is not int or turn_after <= turn_before
                        or type(row.get("recipient_status_after")) is not str
                        or row.get("recipient_status_after") not in {"idle", "working", "done", "blocked", "error"}
                        or not hex32(row.get("attempt"))):
                    return "hold"
            expected_recipient = f"{intent.get('team')}-{expected_target}"
            sender_fields = (
                row.get("sender_team") == intent.get("team")
                and row.get("sender_name") == intent.get("by")
                and row.get("sender_role") == intent.get("by_role")
                and row.get("sender_address") == intent.get("by_terminal")
                and row.get("sender_session") == intent.get("by_session")
                and row.get("sender_created_ms") == intent.get("by_created_ms")
                and row.get("sender_pid") == intent.get("by_pid")
            )
            recipient_fields = (
                row.get("recipient_team") == intent.get("team")
                and row.get("recipient_name") == expected_recipient
                and row.get("recipient_role") == expected_target
                and row.get("recipient_kind") == "codex"
            )
            if (row.get("target") != intent.get("target") or row.get("text") != intent.get("text")
                    or row.get("team") != intent.get("team") or not sender_fields or not recipient_fields
                    or not positive_identity(row, "sender") or not positive_identity(row, "recipient")):
                return "hold"
        if kind == "attempt":
            attempts += 1
            if (row.get("id") in attempt_ids or count_action_identity("allocate-transport-attempt", row.get("id")) != 1
                    or count_action_identity("allocate-transport-receipt", row.get("id"))):
                return "hold"
            attempt_ids.add(row.get("id"))
            last_attempt = row
        if kind == "receipt":
            if count_action_identity("allocate-transport-receipt", row.get("id")) != 1 or count_action_identity("allocate-transport-attempt", row.get("id")):
                return "hold"
            if (last_attempt is None or row.get("attempt") != last_attempt.get("id")
                    or not same_identity(last_attempt, row, "sender")
                    or not same_identity(last_attempt, row, "recipient")):
                return "hold"
        if kind == "delivered" and attempts and state != "received":
            return "hold"
        state = ORACLE_TRANSITIONS.get(state, {}).get(kind, "hold")
        if state == "hold":
            return "hold"
    return {"intended": "hold", "attempted": "hold", "received": "proof"}.get(state, state)


def reset_host(hc: AllocateHc) -> None:
    hc.transport.clear()
    hc.keys.clear()
    hc.mode = "success"
    for name in ("dev-sol1", "dev-sol2"):
        hc.members[name].update(status="idle", turn=4)


def rows_for_shape(hc, tmp_path: Path, shape: str) -> list[dict]:
    write_rows(tmp_path, [])
    reset_host(hc)
    if shape == "empty":
        rows = []
    elif shape == "unnotified":
        hc.members["dev-sol2"]["status"] = "working"
        assert allocate_cli() == 1
        rows = [row for row in events(tmp_path) if row["action"] == "allocate"]
    elif shape == "refused-noattempt":
        hc.members["dev-sol2"]["status"] = "working"
        assert allocate_cli() == 1
        rows = events(tmp_path)
    elif shape == "refused-attempt":
        rows, _intent, _attempt, _unsent = first_refused_rows(hc, tmp_path)
    elif shape == "receipt-crash":
        production_uncertain_receipt(hc, tmp_path)
        rows = events(tmp_path)
    elif shape == "delivered":
        assert allocate_cli() == 0
        rows = events(tmp_path)
    elif shape == "uncertain":
        hc.mode = "ambiguous"
        assert allocate_cli() == 1
        rows = events(tmp_path)
    elif shape == "legacy-delivered":
        hc.members["dev-sol2"]["status"] = "working"
        assert allocate_cli() == 1
        rows = [row for row in events(tmp_path) if row["action"] != "allocate-notice-unsent"]
        intent = next(row for row in rows if row["action"] == "allocate-notice-intent")
        rows.append({"at": "synthetic", "action": "allocate-notice-delivered",
                     "lifecycle": intent["lifecycle"], "notice": intent["id"], "reason": "legacy delivered"})
    elif shape == "foreign-unrelated":
        rows, intent, attempt, _unsent = first_refused_rows(hc, tmp_path)
        foreign = copy.deepcopy(attempt)
        foreign["id"] = other_hex(attempt["id"])
        mutate_field(foreign, "lifecycle", "wrong")
        mutate_field(foreign, "notice", "wrong")
        rows.extend([foreign, receipt_for_attempt(foreign, receipt_id="e" * 32)])
    else:
        raise AssertionError(shape)
    return copy.deepcopy(rows)


def generated_fresh_hex(excluded: set[str], start: int = 0) -> str:
    alphabet = "abcdef0123456789"
    for offset in range(len(alphabet)):
        candidate = alphabet[(start + offset) % len(alphabet)] * 32
        if candidate not in excluded:
            return candidate
    raise AssertionError("no fresh hex")


def mutate_sequence(rows: list[dict], mutation: str) -> list[dict]:
    rows = copy.deepcopy(rows)
    intent = next((row for row in rows if row["action"] == "allocate-notice-intent"), None)
    attempts = [row for row in rows if row["action"] == "allocate-transport-attempt"]
    receipts = [row for row in rows if row["action"] == "allocate-transport-receipt"]
    outcomes = [row for row in rows if row["action"].startswith("allocate-notice-") and row["action"] != "allocate-notice-intent"]
    if mutation == "duplicate-allocation":
        index = next(index for index, row in enumerate(rows) if row["action"] == "allocate")
        rows.insert(index + 1, copy.deepcopy(rows[index]))
    elif mutation == "duplicate-intent" and intent:
        rows.insert(rows.index(intent) + 1, dict(intent, id=other_hex(intent["id"])))
    elif mutation == "reverse-allocation-intent" and intent:
        first = next(index for index, row in enumerate(rows) if row["action"] == "allocate")
        second = rows.index(intent)
        rows[first], rows[second] = rows[second], rows[first]
    elif mutation == "delete-intent":
        rows = [row for row in rows if row["action"] != "allocate-notice-intent"]
    elif mutation == "attempt-before-intent" and intent and attempts:
        rows.remove(attempts[0])
        rows.insert(rows.index(intent), attempts[0])
    elif mutation == "missing-unsent-notice" and outcomes:
        unsent = next((row for row in rows if row["action"] == "allocate-notice-unsent"), None)
        if unsent is None:
            raise AssertionError("no unsent")
        unsent.pop("notice", None)
    elif mutation == "wrong-attempt-notice" and attempts:
        attempts[-1]["notice"] = other_hex(attempts[-1]["notice"])
    elif mutation == "missing-receipt-lifecycle" and receipts:
        receipts[-1].pop("lifecycle", None)
    elif mutation == "wrong-intent-lifecycle" and intent:
        mutate_field(intent, "lifecycle", "wrong")
    elif mutation == "wrong-intent-team" and intent:
        intent["team"] = "ops"
    elif mutation == "reused-attempt-id" and len(attempts) >= 1:
        rows.append(copy.deepcopy(attempts[-1]))
    elif mutation == "outcome-after-terminal" and intent:
        rows.append({"at": "synthetic", "action": "allocate-notice-uncertain",
                     "lifecycle": intent["lifecycle"], "notice": intent["id"], "reason": "late conflict"})
    elif mutation == "unsent-before-receipt" and intent and receipts:
        receipt_index = rows.index(receipts[-1])
        rows.insert(receipt_index, {"at": "synthetic", "action": "allocate-notice-unsent",
                                    "lifecycle": intent["lifecycle"], "notice": intent["id"],
                                    "reason": "contradictory no transport"})
    elif mutation == "delete-receipt":
        rows = [row for row in rows if row["action"] != "allocate-transport-receipt"]
    elif mutation == "null-attempt-lifecycle" and attempts:
        attempts[-1]["lifecycle"] = None
    elif mutation == "wrong-receipt-notice" and receipts:
        receipts[-1]["notice"] = other_hex(receipts[-1]["notice"])
    elif mutation == "missing-receipt-attempt" and receipts:
        receipts[-1].pop("attempt", None)
    elif mutation == "reused-receipt-id" and receipts:
        rows.append(copy.deepcopy(receipts[-1]))
    elif mutation == "null-sender-pid" and attempts:
        attempts[-1]["sender_pid"] = None
    elif mutation == "wrong-recipient-session" and receipts:
        receipts[-1]["recipient_session"] = "session-replaced"
    elif mutation == "wrong-target" and attempts:
        attempts[-1]["target"] = "sol1"
    elif mutation == "conflicting-sender-role" and attempts:
        attempts[-1]["sender_role"] = "astra"
    elif mutation == "delete-attempt":
        rows = [row for row in rows if row["action"] != "allocate-transport-attempt"]
    elif mutation == "receipt-before-attempt" and attempts and receipts:
        attempt = attempts[-1]
        receipt = receipts[-1]
        rows.remove(attempt)
        rows.insert(rows.index(receipt) + 1, attempt)
    elif mutation == "null-unsent-notice" and outcomes:
        unsent = next((row for row in rows if row["action"] == "allocate-notice-unsent"), None)
        if unsent is None:
            raise AssertionError("no unsent")
        unsent["notice"] = None
    elif mutation == "wrong-unsent-lifecycle" and outcomes:
        unsent = next((row for row in rows if row["action"] == "allocate-notice-unsent"), None)
        if unsent is None:
            raise AssertionError("no unsent")
        mutate_field(unsent, "lifecycle", "wrong")
    elif mutation == "reused-attempt-after-unsent" and attempts:
        rows.append(copy.deepcopy(attempts[-1]))
    elif mutation == "claim-without-notice-evidence":
        rows.append({"at": "synthetic", "action": "claim", "id": "f" * 32,
                     "by": "dev-sol2", "holder": "dev-sol2", "task": "Q-2269",
                     "terminal": TERMINALS["sol2"], "session": "session-sol2"})
    elif mutation == "delete-unsent":
        rows = [row for row in rows if row["action"] != "allocate-notice-unsent"]
    elif mutation == "unsent-before-attempt" and attempts and outcomes:
        unsent = next(row for row in rows if row["action"] == "allocate-notice-unsent")
        rows.remove(unsent)
        rows.insert(rows.index(attempts[0]), unsent)
    elif mutation == "foreign-reused-attempt-id" and attempts:
        foreign = copy.deepcopy(attempts[-1])
        mutate_field(foreign, "lifecycle", "wrong")
        mutate_field(foreign, "notice", "wrong")
        rows.append(foreign)
    elif mutation in {
        "foreign-receipt-current-attempt-before-unsent",
        "foreign-receipt-current-attempt-after-unsent",
        "foreign-receipt-current-attempt-before-attempt",
    } and attempts:
        foreign_receipt = receipt_for_attempt(attempts[-1], receipt_id="c" * 32)
        mutate_field(foreign_receipt, "lifecycle", "wrong")
        mutate_field(foreign_receipt, "notice", "wrong")
        if mutation.endswith("before-attempt"):
            rows.insert(rows.index(attempts[-1]), foreign_receipt)
        else:
            unsent = next((row for row in rows if row["action"] == "allocate-notice-unsent"), None)
            if unsent is None:
                raise AssertionError("no unsent")
            offset = 0 if mutation.endswith("before-unsent") else 1
            rows.insert(rows.index(unsent) + offset, foreign_receipt)
    elif mutation == "foreign-receipt-malformed-attempt-type" and attempts:
        foreign_receipt = receipt_for_attempt(attempts[-1], receipt_id="c" * 32)
        mutate_field(foreign_receipt, "lifecycle", "wrong")
        mutate_field(foreign_receipt, "notice", "wrong")
        foreign_receipt["attempt"] = []
        rows.append(foreign_receipt)
    elif mutation == "foreign-receipt-unmatched-attempt" and attempts:
        foreign_receipt = receipt_for_attempt(attempts[-1], receipt_id="c" * 32)
        mutate_field(foreign_receipt, "lifecycle", "wrong")
        mutate_field(foreign_receipt, "notice", "wrong")
        foreign_receipt["attempt"] = "7" * 32 if attempts[-1]["id"] != "7" * 32 else "6" * 32
        rows.append(foreign_receipt)
    elif mutation == "foreign-receipt-malformed-status-type" and attempts:
        foreign_receipt = receipt_for_attempt(attempts[-1], receipt_id="c" * 32)
        mutate_field(foreign_receipt, "lifecycle", "wrong")
        mutate_field(foreign_receipt, "notice", "wrong")
        foreign_receipt["recipient_status_before"] = []
        rows.append(foreign_receipt)
    elif mutation == "list-attempt-status" and attempts:
        attempts[-1]["recipient_status_before"] = []
    elif mutation == "object-attempt-status" and attempts:
        attempts[-1]["recipient_status_before"] = {}
    elif mutation == "null-receipt-status-after" and receipts:
        receipts[-1]["recipient_status_after"] = None
    elif mutation == "bool-receipt-attempt-reference" and receipts:
        receipts[-1]["attempt"] = True
    elif mutation == "missing-receipt-status-before" and receipts:
        receipts[-1].pop("recipient_status_before", None)
    elif mutation == "wrong-receipt-attempt-reference" and receipts:
        receipts[-1]["attempt"] = "bogus"
    elif mutation == "receipt-id-reuses-attempt-id" and attempts and receipts:
        receipts[-1]["id"] = attempts[-1]["id"]
    elif mutation == "duplicate-unsent" and outcomes:
        unsent = next((row for row in rows if row["action"] == "allocate-notice-unsent"), None)
        if unsent is None:
            raise AssertionError("no unsent")
        rows.append(copy.deepcopy(unsent))
    elif mutation == "foreign-unique-transport" and attempts:
        foreign = copy.deepcopy(attempts[-1])
        foreign["id"] = "9" * 32 if attempts[-1]["id"] != "9" * 32 else "8" * 32
        mutate_field(foreign, "lifecycle", "wrong")
        mutate_field(foreign, "notice", "wrong")
        rows.extend([foreign, receipt_for_attempt(foreign, receipt_id="a" * 32)])
    elif mutation in {
        "foreign-receipt-mismatched-lifecycle",
        "foreign-receipt-mismatched-notice",
        "foreign-receipt-conflicting-participant",
        "foreign-receipt-conflicting-turn",
        "foreign-receipt-forward-reference",
        "foreign-duplicate-receipt-reference",
        "foreign-duplicate-attempt-before",
        "foreign-duplicate-attempt-after",
    } and attempts:
        foreign = copy.deepcopy(attempts[-1])
        excluded = {foreign["id"], foreign["lifecycle"], foreign["notice"]}
        foreign["id"] = generated_fresh_hex(excluded, 0)
        excluded.add(foreign["id"])
        foreign["lifecycle"] = generated_fresh_hex(excluded, 1)
        excluded.add(foreign["lifecycle"])
        foreign["notice"] = generated_fresh_hex(excluded, 2)
        excluded.add(foreign["notice"])
        foreign_receipt = receipt_for_attempt(foreign, receipt_id=generated_fresh_hex(excluded, 3))
        if mutation == "foreign-receipt-mismatched-lifecycle":
            foreign_receipt["lifecycle"] = generated_fresh_hex({foreign["lifecycle"]}, 4)
        elif mutation == "foreign-receipt-mismatched-notice":
            foreign_receipt["notice"] = generated_fresh_hex({foreign["notice"]}, 4)
        elif mutation == "foreign-receipt-conflicting-participant":
            foreign_receipt["sender_pid"] += 1
        elif mutation == "foreign-receipt-conflicting-turn":
            foreign_receipt["recipient_turn_before"] -= 1
        if mutation == "foreign-receipt-forward-reference":
            rows.extend([foreign_receipt, foreign])
        elif mutation == "foreign-duplicate-attempt-before":
            rows.extend([copy.deepcopy(foreign), foreign, foreign_receipt])
        elif mutation == "foreign-duplicate-attempt-after":
            rows.extend([foreign, foreign_receipt, copy.deepcopy(foreign)])
        else:
            rows.extend([foreign, foreign_receipt])
        if mutation == "foreign-duplicate-receipt-reference":
            second = copy.deepcopy(foreign_receipt)
            second["id"] = generated_fresh_hex({foreign_receipt["id"], foreign["id"]}, 5)
            rows.append(second)
    else:
        raise AssertionError(f"bad case mutation {mutation}")
    return rows


VALID_SHAPES = [
    "empty", "unnotified", "refused-noattempt", "refused-attempt", "receipt-crash",
    "delivered", "uncertain", "legacy-delivered", "foreign-unrelated",
]
INVALID_CASES = [
    ("refused-attempt", "duplicate-allocation"),
    ("refused-attempt", "duplicate-intent"),
    ("refused-attempt", "reverse-allocation-intent"),
    ("refused-attempt", "delete-intent"),
    ("refused-attempt", "attempt-before-intent"),
    ("refused-attempt", "missing-unsent-notice"),
    ("refused-attempt", "wrong-attempt-notice"),
    ("receipt-crash", "missing-receipt-lifecycle"),
    ("receipt-crash", "wrong-intent-lifecycle"),
    ("receipt-crash", "reused-attempt-id"),
    ("delivered", "outcome-after-terminal"),
    ("receipt-crash", "unsent-before-receipt"),
    ("delivered", "delete-receipt"),
    ("receipt-crash", "null-attempt-lifecycle"),
    ("receipt-crash", "wrong-receipt-notice"),
    ("receipt-crash", "missing-receipt-attempt"),
    ("receipt-crash", "reused-receipt-id"),
    ("receipt-crash", "null-sender-pid"),
    ("receipt-crash", "wrong-recipient-session"),
    ("receipt-crash", "wrong-target"),
    ("receipt-crash", "conflicting-sender-role"),
    ("receipt-crash", "delete-attempt"),
    ("receipt-crash", "receipt-before-attempt"),
    ("refused-attempt", "null-unsent-notice"),
    ("refused-attempt", "wrong-unsent-lifecycle"),
    ("refused-attempt", "reused-attempt-after-unsent"),
    ("receipt-crash", "wrong-intent-team"),
    ("unnotified", "claim-without-notice-evidence"),
    ("refused-attempt", "delete-unsent"),
    ("refused-attempt", "unsent-before-attempt"),
    ("refused-attempt", "foreign-reused-attempt-id"),
    ("refused-attempt", "foreign-receipt-current-attempt-before-unsent"),
    ("refused-attempt", "foreign-receipt-current-attempt-after-unsent"),
    ("refused-attempt", "foreign-receipt-current-attempt-before-attempt"),
    ("refused-attempt", "foreign-receipt-malformed-attempt-type"),
    ("refused-attempt", "foreign-receipt-unmatched-attempt"),
    ("refused-attempt", "foreign-receipt-mismatched-lifecycle"),
    ("refused-attempt", "foreign-receipt-mismatched-notice"),
    ("refused-attempt", "foreign-receipt-conflicting-participant"),
    ("refused-attempt", "foreign-receipt-conflicting-turn"),
    ("refused-attempt", "foreign-receipt-forward-reference"),
    ("refused-attempt", "foreign-duplicate-receipt-reference"),
    ("refused-attempt", "foreign-duplicate-attempt-before"),
    ("refused-attempt", "foreign-duplicate-attempt-after"),
    ("refused-attempt", "foreign-receipt-malformed-status-type"),
    ("refused-attempt", "list-attempt-status"),
    ("refused-attempt", "object-attempt-status"),
    ("receipt-crash", "null-receipt-status-after"),
    ("receipt-crash", "bool-receipt-attempt-reference"),
    ("receipt-crash", "missing-receipt-status-before"),
    ("receipt-crash", "wrong-receipt-attempt-reference"),
    ("delivered", "receipt-id-reuses-attempt-id"),
]


def test_q2269_seeded_declarative_oracle_valid_and_invalid_sequences(hc, tmp_path, capsys):
    valid_runs = 0
    invalid_runs = 0
    covered_shapes = set()
    covered_mutations = set()
    for seed in range(226900, 226904):
        shapes = list(VALID_SHAPES)
        random.Random(seed).shuffle(shapes)
        for shape in shapes:
            rows = rows_for_shape(hc, tmp_path, shape)
            expected = oracle_state(rows)
            write_rows(tmp_path, rows)
            before = events_path(tmp_path).read_bytes()
            reset_host(hc)
            rc = allocate_cli()
            after = events_path(tmp_path).read_bytes()
            if expected in {"empty", "unnotified", "retryable"}:
                assert rc == 0, (seed, shape, expected, rows)
                assert len(hc.transport) == 1
                assert after != before
            elif expected == "done":
                assert rc == 0, (seed, shape, expected, rows)
                assert hc.transport == []
                assert after == before
            else:
                assert rc == 1, (seed, shape, expected, rows)
                assert hc.transport == []
                assert after == before
            valid_runs += 1

            # Exercise the independent cross-pod no-proof entry point against
            # the same original sequence.  Positive delivered/unnotified or
            # positive no-transport authority may support reallocation; open or
            # contradictory states must hold byte-for-byte.
            write_rows(tmp_path, rows)
            before = events_path(tmp_path).read_bytes()
            reset_host(hc)
            cross_rc = main(["fly", "allocate", "pod1"])
            after = events_path(tmp_path).read_bytes()
            if expected in {"empty", "unnotified", "retryable", "done"}:
                assert cross_rc == 0, (seed, shape, expected, "cross", rows)
                assert len(hc.transport) == 1
                assert hc.transport[0][0] == "dev-sol1"
                assert after != before
            else:
                assert cross_rc == 1, (seed, shape, expected, "cross", rows)
                assert hc.transport == []
                assert after == before
            valid_runs += 1
            covered_shapes.add(shape)

        cases = list(INVALID_CASES)
        random.Random(seed + 17).shuffle(cases)
        for shape, mutation in cases:
            rows = mutate_sequence(rows_for_shape(hc, tmp_path, shape), mutation)
            assert oracle_state(rows) == "hold", (seed, shape, mutation)
            write_rows(tmp_path, rows)
            before = events_path(tmp_path).read_bytes()
            reset_host(hc)
            capsys.readouterr()
            assert allocate_cli() == 1, (seed, shape, mutation)
            same_error = capsys.readouterr().err
            assert "Traceback" not in same_error
            assert "allocation" in same_error or "notice" in same_error or "flying seat" in same_error
            assert events_path(tmp_path).read_bytes() == before
            assert hc.transport == []
            assert main(["fly", "allocate", "pod1"]) == 1
            cross_error = capsys.readouterr().err
            assert "Traceback" not in cross_error
            assert "allocation" in cross_error or "notice" in cross_error or "flying seat" in cross_error
            assert events_path(tmp_path).read_bytes() == before
            assert hc.transport == []
            invalid_runs += 1
            covered_mutations.add(mutation)

    assert valid_runs == 72
    assert invalid_runs == 208
    assert covered_shapes == set(VALID_SHAPES)
    assert covered_mutations == {mutation for _shape, mutation in INVALID_CASES}

def test_q2269_seeded_compound_mutations_use_oracle_verdict_instead_of_assuming_invalid(hc, tmp_path):
    mutations = [mutation for _shape, mutation in INVALID_CASES] + [
        "duplicate-unsent", "foreign-unique-transport",
    ]
    valid_after_mutation = 0
    invalid_after_mutation = 0
    for seed in range(226920, 226924):
        rng = random.Random(seed)
        shape = rng.choice([shape for shape in VALID_SHAPES if shape != "empty"])
        rows = rows_for_shape(hc, tmp_path, shape)
        applied = []
        for _ in range(rng.randint(1, 3)):
            for _attempt in range(len(mutations)):
                mutation = rng.choice(mutations)
                try:
                    rows = mutate_sequence(rows, mutation)
                    applied.append(mutation)
                    break
                except AssertionError:
                    continue
        assert applied
        expected = oracle_state(rows)
        write_rows(tmp_path, rows)
        before = events_path(tmp_path).read_bytes()
        reset_host(hc)
        rc = allocate_cli()
        after = events_path(tmp_path).read_bytes()
        if expected in {"empty", "unnotified", "retryable"}:
            assert rc == 0, (seed, shape, applied, expected)
            assert len(hc.transport) == 1
            assert after != before
            valid_after_mutation += 1
        elif expected == "done":
            assert rc == 0, (seed, shape, applied, expected)
            assert hc.transport == []
            assert after == before
            valid_after_mutation += 1
        else:
            assert rc == 1, (seed, shape, applied, expected)
            assert hc.transport == []
            assert after == before
            invalid_after_mutation += 1
    for shape, mutation in [
        ("refused-noattempt", "duplicate-unsent"),
        ("refused-attempt", "foreign-unique-transport"),
    ]:
        rows = mutate_sequence(rows_for_shape(hc, tmp_path, shape), mutation)
        assert oracle_state(rows) == "retryable"
        write_rows(tmp_path, rows)
        reset_host(hc)
        assert allocate_cli() == 0
        assert len(hc.transport) == 1
        valid_after_mutation += 1
    assert valid_after_mutation > 0
    assert invalid_after_mutation > 0
