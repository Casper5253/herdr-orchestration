"""Q-3123: close only proven held receipts and repair one complete composer draft."""

import datetime as dt
import json

from hx import say, say_intent, say_proof
from test_q2018_busy_codex import BODY, ENVELOPE, SID, TEXT, record, scenario  # noqa: F401


def _held_record(hc, name, **changes):
    hc.outbox.mkdir(parents=True, exist_ok=True)
    path = hc.outbox / (name.ljust(32, "0")[:32] + ".json")
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    row = {
        "id": path.stem,
        "sender": "dev-lead",
        "sender_key": "dev__lead",
        "target": "dev-sol-orch",
        "body": BODY,
        "text": TEXT,
        "created_at": now,
        "updated_at": now,
        "state": "uncertain",
        "receipt": "queued",
        "delivered": False,
        "note": "held by receiver; do not retry",
        "session_id": SID,
        "receipt_evidence": {"sent_turn": 7, "session_id": SID},
        "proof": say_proof.capture(path, hc.sol_orch, hc.lead, TEXT),
        "history": [
            {"state": "held", "at": now},
            {"state": "accepted", "at": now, "note": "transport intent; do not retry"},
            {"state": "queued", "at": now, "note": "held by receiver; do not retry"},
        ],
    }
    row.update(changes)
    path.write_text(json.dumps(row, indent=2) + "\n", encoding="utf-8")
    return path, row


def test_a_held_record_closes_when_the_same_receiver_started_a_turn(scenario):  # noqa: F811
    hc = scenario("started-turn")
    path, row = _held_record(hc, "a1")
    hc.sol_orch["turn"] = 8

    assert say._close_started_receipt(hc, path, row)

    closed = record(path)
    assert closed["state"] == "delivered"
    assert closed["receipt"] == "submitted"
    assert closed["receipt_evidence"]["receipt_closure"]["observed_turn"] == 8
    assert closed["history"][-1]["state"] == "acknowledged"
    assert hc.calls == [] and hc.keys == []


def test_pending_replay_closes_a_started_held_record_without_a_new_send(scenario, capsys):  # noqa: F811
    hc = scenario("retry-closure")
    path, _ = _held_record(hc, "a2")
    hc.sol_orch["turn"] = 8

    assert say.retry_pending(record_id=path.stem) == 0

    assert record(path)["state"] == "delivered"
    assert hc.calls == [] and hc.keys == []
    assert "Confirmed" in capsys.readouterr().out


def test_no_turn_or_a_changed_session_stays_uncertain(scenario):  # noqa: F811
    for name, changes in (
            ("b1", {}),
            ("b2", {"receipt_evidence": {"sent_turn": 7, "session_id": "other"}}),
            ("b3", {"receipt_evidence": {"sent_turn": 8, "session_id": SID}})):
        hc = scenario(name)
        path, row = _held_record(hc, name, **changes)
        before = path.read_bytes()
        assert not say._close_started_receipt(hc, path, row)
        assert path.read_bytes() == before


def test_a_visible_composer_copy_is_never_closed_as_mere_absence(scenario):  # noqa: F811
    hc = scenario("visible-composer")
    path, row = _held_record(hc, "c1")
    hc.sol_orch["turn"] = 8
    hc.draft = ENVELOPE

    assert not say._close_started_receipt(hc, path, row)
    assert record(path)["state"] == "uncertain"


def test_a_complete_own_team_composer_gets_exactly_one_enter(scenario):  # noqa: F811
    hc = scenario("complete-composer")
    path, row = _held_record(hc, "d1")
    hc.draft = ENVELOPE
    hc.history = "terminal t99 finished\n"

    assert say_proof.late(hc, path, row)

    assert hc.keys == ["enter"]
    assert hc.draft == ""
    assert record(path)["enter_used"] is True
    assert record(path)["state"] == "uncertain"
    assert not say_proof.late(hc, path, record(path))
    assert hc.keys == ["enter"]


def test_human_text_around_the_envelope_is_never_submitted(scenario):  # noqa: F811
    hc = scenario("human-text")
    path, row = _held_record(hc, "e1")
    hc.draft = "please keep this human text " + ENVELOPE

    assert not say_proof.late(hc, path, row)
    assert hc.keys == []
    assert record(path)["state"] == "uncertain"
    assert "enter_used" not in record(path)


def test_the_turn_evidence_rule_requires_the_same_bound_session(scenario):  # noqa: F811
    hc = scenario("pure-turn-rule")
    _, row = _held_record(hc, "f1")
    live = hc.sol_orch.copy()
    live["turn"] = 8
    assert say_intent._started_turn_after_held_receipt(row, live)
    live["session_id"] = "replacement"
    assert not say_intent._started_turn_after_held_receipt(row, live)


def test_long_report_pointer_carries_its_unique_id_near_the_start(tmp_path):
    first = tmp_path / ".hx" / "outbox" / "dev__lead" / ("1" * 32 + ".json")
    second = first.with_name("2" * 32 + ".json")
    one = say._pointer_message("dev-lead", first, title="same report title")
    two = say._pointer_message("dev-lead", second, title="same report title")

    assert one is not None and two is not None and one != two
    assert one.startswith(f"[team from dev-lead] Long report ready {first.stem}")
    assert len(one) <= say.POINTER_MAX_CHARS and len(two) <= say.POINTER_MAX_CHARS
