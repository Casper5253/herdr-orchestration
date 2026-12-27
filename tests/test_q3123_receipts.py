"""Q-3123: passive receipt closure needs proof tied to the original session."""

import datetime as dt
import json

from hx import say, say_proof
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
        "receipt_evidence": {"sent_turn": 7, "session_id": SID, "samples": []},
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


def test_unrelated_input_and_empty_composer_do_not_close_but_exact_input_does(scenario, capsys):  # noqa: F811
    hc = scenario("exact-input-closure")
    path, _ = _held_record(hc, "a1")

    hc.accept("unrelated human input")
    hc.sol_orch["turn"] = 8
    assert say.retry_pending(record_id=path.stem) == 1
    first = record(path)
    assert first["state"] == "uncertain"
    assert hc.calls == [] and hc.keys == []
    assert "Confirmed" not in capsys.readouterr().out

    hc.accept()
    assert say.retry_pending(record_id=path.stem) == 0
    closed = record(path)
    assert closed["state"] == "delivered"
    assert closed["receipt"] == "submitted"
    assert closed["note"] == "exact user input in original session"
    assert closed["receipt_evidence"] == {"sent_turn": 7, "session_id": SID, "samples": []}
    assert hc.calls == [] and hc.keys == []
    assert "Confirmed" in capsys.readouterr().out


def test_a_human_authored_exact_draft_during_replay_gets_no_key_or_state_change(scenario):  # noqa: F811
    hc = scenario("human-exact-draft")
    path, _ = _held_record(hc, "b1")
    hc.draft = ENVELOPE
    before = path.read_bytes()

    assert say.retry_pending(record_id=path.stem) == 1

    assert path.read_bytes() == before
    assert hc.calls == [] and hc.keys == [] and hc.draft == ENVELOPE


def test_missing_or_mismatched_session_proof_stays_uncertain(scenario):  # noqa: F811
    for name, changes, replace_session in (
            ("c1", {"proof": None}, False),
            ("c2", {}, True)):
        hc = scenario(name)
        path, _ = _held_record(hc, name, **changes)
        if replace_session:
            hc.sol_orch["session_id"] = "replacement"
        hc.accept()
        before = path.read_bytes()

        assert say.retry_pending(record_id=path.stem) == 1
        assert path.read_bytes() == before
        assert hc.calls == [] and hc.keys == []


def test_long_report_pointer_keeps_prefix_title_size_and_unique_early_id(tmp_path):
    first = tmp_path / ".hx" / "outbox" / "dev__lead" / ("1" * 32 + ".json")
    second = first.with_name("2" * 32 + ".json")
    one = say._pointer_message("dev-lead", first, title="same report title")
    two = say._pointer_message("dev-lead", second, title="same report title")

    assert one is not None and two is not None and one != two
    assert one.startswith(f"[team from dev-lead] Long report ready {first.stem}")
    assert "same report title" in one and str(first.resolve()) in one
    assert len(one) <= say.POINTER_MAX_CHARS and len(two) <= say.POINTER_MAX_CHARS


def test_long_batch_pointer_still_names_batch_messages(tmp_path):
    path = tmp_path / ".hx" / "outbox" / "dev__lead" / ("3" * 32 + ".json")
    pointer = say._pointer_message(
        "dev-lead", path,
        title="2 queued messages. Read batch_messages in order. First body")

    assert pointer is not None
    assert "batch_messages" in pointer
    assert len(pointer) <= say.POINTER_MAX_CHARS
