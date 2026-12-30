"""Q-3123: passive receipt closure needs proof tied to the original session."""

import datetime as dt
import json
import os
import tempfile
from pathlib import Path

import pytest

from hx import ledger, say, say_composer, say_intent, say_outbox, say_proof, say_replay
from test_q2018_busy_codex import BODY, ENVELOPE, SID, TEXT, record, scenario  # noqa: F401
from test_say_receipts import _CODEX_IDLE_EMPTY, fake, steering_host, v1_steering  # noqa: F401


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


def _iso(seconds):
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=seconds)).isoformat()


def _brief_pair(hc, monkeypatch):
    brief = hc.root / ".hx" / "briefs" / "q3123.md"
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text("Jotarium: Q-3123\nDo the corrected receipt work.\n", encoding="utf-8")

    def write(body, message_id, created, state):
        wire = f"[team from dev-lead] {body}"
        with monkeypatch.context() as patch:
            patch.setattr(say_outbox, "_now", lambda: created)
            path = say_outbox._write_outbox(
                "dev__lead", "dev-lead", "dev-sol-orch", body, wire,
                task_id="Q-3123", session_id=SID, message_id=message_id)
        if state == "queued-busy":
            say_outbox._write_state(path, state, note="worker working; queued until idle")
        elif state == "uncertain":
            say_outbox._write_state(
                path, state, receipt="queued", delivered=False,
                note="held by receiver; do not retry",
                proof=say_proof.capture(path, hc.sol_orch, hc.lead, wire),
                receipt_evidence={"sent_turn": 7, "session_id": SID, "samples": []})
        return path

    old_body = f"New brief: read {brief.as_posix()} and do exactly that."
    new_body = f"Correction: read {brief.as_posix()} and follow it completely."
    old = write(old_body, "a" * 32, _iso(-600), "queued-busy")
    new = write(new_body, "b" * 32, _iso(-300), "uncertain")
    return old, new


def _acknowledge(path):
    row = record(path)
    row["history"].append({"state": "acknowledged", "at": row["updated_at"]})
    row["receipt_evidence"] = {"sent_turn": 8, "session_id": row.get("session_id"),
                               "samples": [{"probe": "synthetic"}]}
    path.write_text(json.dumps(row, indent=2) + "\n", encoding="utf-8")


def _truncated_batch(v1_steering, monkeypatch, *, older_state="queued-busy",
                     older_id=None, current_id=None):
    hc = v1_steering
    sender = hc.members["dev-lead"]
    monkeypatch.setattr(hc, "own", lambda: sender)
    key = say._sender_key(sender)
    bodies = ["Earlier brief " + "x" * 350, "Cloud ended turn 17."]
    old = say._write_outbox(
        key, sender["name"], "dev-sol2", bodies[0], say.with_header(sender["name"], bodies[0]),
        message_id=older_id)
    say._write_state(old, older_state)

    base = say._pointer_message(sender["name"], old)
    assert base is not None
    instruction_prefix = "2 queued messages. Read "
    monkeypatch.setattr(say, "POINTER_MAX_CHARS", len(base) + 3 + len(instruction_prefix))
    assert say.say("sol2", bodies[1], topic="stall:cloud2", delivery_id=current_id) == 1
    assert hc.sent == [] and hc.keys == []

    entries = say._scan_sender_entries(key)
    by_body = {row.get("body"): (path, row) for path, row in entries if row}
    assert set(by_body) == set(bodies)
    current_path, current = by_body[bodies[1]]
    assert current["note"] == "batch pointer too long"
    assert say._record_state(current) == "pending"
    return hc, sender, key, bodies, old, current_path


def _m688_record(v1_steering, monkeypatch, *, state="queued-busy", queued_after_hold=False):
    """Synthetic relative shape of M688: held, busy 0.857s later, retried after 1h25m22.449s."""
    hc = v1_steering
    sender = hc.members["dev-lead"]
    monkeypatch.setattr(hc, "own", lambda: sender)
    key = say._sender_key(sender)
    body = "Synthetic M688 idle-receiver instruction."
    wire = say.with_header(sender["name"], body)
    held = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=5122.449)
    busy = held + dt.timedelta(seconds=0.857)
    with monkeypatch.context() as patch:
        patch.setattr(say_outbox, "_now", lambda: held.isoformat())
        path = say._write_outbox(key, sender["name"], "dev-sol2", body, wire)
    with monkeypatch.context() as patch:
        patch.setattr(say_outbox, "_now", lambda: busy.isoformat())
        if state == "queued-busy":
            fields = {"queued_after_hold": True} if queued_after_hold else {}
            say._write_state(path, state, note="worker working; queued until idle", **fields)
        elif state == "uncertain":
            destination = hc.members["dev-sol2"]
            say._write_state(
                path, state, receipt="queued", delivered=False,
                note="held by receiver; do not retry",
                proof=say_proof.capture(path, destination, sender, wire),
                receipt_evidence={"sent_turn": 7, "session_id": destination.get("session_id"),
                                  "samples": []})
        else:
            raise AssertionError(state)
    return hc, sender, path, body, wire


def test_unrelated_input_and_empty_composer_do_not_close_but_exact_input_does(scenario, capsys):  # noqa: F811
    hc = scenario("exact-input-closure")
    path, _ = _held_record(hc, "a1")

    hc.accept("unrelated human input")
    hc.sol_orch["turn"] = 8
    say.retry_pending(record_id=path.stem)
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
    assert sum(row.get("state") == "submitted" for row in closed["history"]) == 1
    assert hc.calls == [] and hc.keys == []
    assert "Confirmed" in capsys.readouterr().out

    closed_bytes = path.read_bytes()
    say.retry_pending(record_id=path.stem)
    assert path.read_bytes() == closed_bytes
    assert hc.calls == [] and hc.keys == []


def test_a_human_authored_exact_draft_during_replay_gets_no_key_or_state_change(scenario):  # noqa: F811
    hc = scenario("human-exact-draft")
    path, _ = _held_record(hc, "b1")
    hc.draft = ENVELOPE
    before = path.read_bytes()

    say.retry_pending(record_id=path.stem)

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

        say.retry_pending(record_id=path.stem)
        assert path.read_bytes() == before
        assert hc.calls == [] and hc.keys == []


def test_newer_uncertain_equivalent_brief_never_supersedes_older(scenario, monkeypatch, capsys):  # noqa: F811
    hc = scenario("uncertain-brief-replacement")
    monkeypatch.setattr(say_intent, "_jotarium_status", lambda ref: "in_progress")
    old, new = _brief_pair(hc, monkeypatch)
    old_row, new_row = record(old), record(new)
    assert old_row["brief_fingerprints"] == new_row["brief_fingerprints"]
    assert say_intent._valid_brief_fingerprints(old_row["brief_fingerprints"])
    assert say_intent._base_identity_match(old_row, new_row)
    assert say_intent._intent_revision(old_row) == say_intent._intent_revision(new_row)

    equivalence_checks = []
    original_equivalent = say_intent._equivalent_delivered_intent

    def observe_equivalent(older, newer):
        result = original_equivalent(older, newer)
        if older.get("id") == old.stem and newer.get("id") == new.stem:
            equivalence_checks.append(result)
        return result

    monkeypatch.setattr(say_intent, "_equivalent_delivered_intent", observe_equivalent)
    hc.accept("unrelated human input")
    hc.sol_orch["turn"] = 8
    capsys.readouterr()

    say.retry_pending(record_id=new.stem)
    assert record(new)["state"] == "uncertain"
    assert not say_intent._acknowledged_start(record(new))
    assert hc.calls == [] and hc.keys == []

    assert say.retry_pending(record_id=old.stem, dry_run=True) == 0
    output = capsys.readouterr().out
    assert f"Would resend {old.stem}" in output
    assert equivalence_checks and all(result is False for result in equivalence_checks)
    after = record(old)
    assert after["state"] == "queued-busy"
    assert "superseded" not in str(after.get("note"))
    assert hc.calls == [] and hc.keys == []


def test_missing_proof_and_human_exact_draft_during_replay_stay_untouched(scenario):  # noqa: F811
    hc = scenario("missing-proof-exact-draft")
    expires = _iso(3600)
    path, _ = _held_record(hc, "d1", proof=None, expires_at=expires)
    hc.draft = ENVELOPE
    before = path.read_bytes()

    say.retry_pending(record_id=path.stem)

    assert path.read_bytes() == before
    assert hc.calls == [] and hc.keys == [] and hc.submits == 0 and hc.draft == ENVELOPE


def test_legacy_record_without_proof_key_and_exact_draft_stays_untouched(scenario):  # noqa: F811
    hc = scenario("legacy-proof-key-absent")
    path, row = _held_record(hc, "e1")
    row.pop("proof")
    path.write_text(json.dumps(row, indent=2) + "\n", encoding="utf-8")
    assert "proof" not in record(path)
    hc.draft = ENVELOPE
    before = path.read_bytes()

    say.retry_pending(record_id=path.stem)

    assert path.read_bytes() == before
    assert hc.calls == [] and hc.keys == [] and hc.submits == 0 and hc.draft == ENVELOPE


def test_legacy_unique_timestamped_original_input_closes_without_a_proof_key(scenario):  # noqa: F811
    hc = scenario("legacy-positive-closure")
    path, row = _held_record(hc, "e2")
    row.pop("proof")
    path.write_text(json.dumps(row, indent=2) + "\n", encoding="utf-8")
    assert "proof" not in record(path)

    hc.accept()
    inputs = []
    for line in hc.log.read_text(encoding="utf-8").splitlines():
        row_data = json.loads(line)
        payload = row_data.get("payload")
        if (row_data.get("type") == "event_msg" and isinstance(payload, dict)
                and payload.get("type") == "user_message" and payload.get("message") == ENVELOPE):
            inputs.append(row_data)
    assert len(inputs) == 1
    created = dt.datetime.fromisoformat(record(path)["created_at"])
    stamped = dt.datetime.fromisoformat(inputs[0]["timestamp"])
    assert created <= stamped

    assert say_replay.reconcile(dry_run=False) == 0

    closed = record(path)
    assert closed["state"] == "delivered"
    assert closed["receipt"] == "submitted"
    assert closed["note"] == "exact user input in original session"
    assert sum(entry.get("state") == "submitted" for entry in closed["history"]) == 1
    assert hc.calls == [] and hc.keys == [] and hc.submits == 0


def test_acknowledged_equivalent_delivery_controls_older_eligibility(scenario, monkeypatch, capsys):  # noqa: F811
    for case, acknowledge, equivalent, expected in (
            ("acknowledged-equivalent", True, True, "Would expire"),
            ("unacknowledged-equivalent", False, False, "Would resend")):
        hc = scenario(case)
        monkeypatch.setattr(say_intent, "_jotarium_status", lambda ref: "in_progress")
        old, new = _brief_pair(hc, monkeypatch)
        say_outbox._write_state(new, "delivered", receipt="submitted")
        if acknowledge:
            _acknowledge(new)
        old_row, new_row = record(old), record(new)
        assert say_intent._base_identity_match(old_row, new_row)
        assert say_intent._intent_revision(old_row) == say_intent._intent_revision(new_row)
        assert say_intent._equivalent_delivered_intent(old_row, new_row) is equivalent
        assert say_intent._acknowledged_start(new_row) is acknowledge
        capsys.readouterr()

        assert say.retry_pending(record_id=old.stem, dry_run=True) == 0
        output = capsys.readouterr().out
        assert f"{expected} {old.stem}" in output
        if acknowledge:
            assert f"equivalent delivered by {new.stem}" in output
        assert record(old)["state"] == "queued-busy"
        assert hc.calls == [] and hc.keys == []


def _assert_targeted_retry_blocked(hc, bodies, old, current):
    before = old.read_bytes()
    assert say.retry_pending(record_id=current.stem) == 1
    assert hc.sent == [] and hc.keys == []
    assert old.read_bytes() == before
    row = record(current)
    assert say._record_state(row) == "pending"
    assert row["note"] == f"older instruction {old.stem} delivery unresolved"
    entries = say._scan_sender_entries(say._sender_key(hc.members["dev-lead"]))
    assert {peer.get("body") for _path, peer in entries if peer} == set(bodies)


def _write_timed_claim(path, monkeypatch, *, pid, age):
    fixed_time = 1_700_000_000.0
    monkeypatch.setattr(say.time, "time", lambda: fixed_time)
    claim = say_outbox._claim_path(path)
    at = dt.datetime.fromtimestamp(fixed_time - age, dt.timezone.utc).isoformat()
    claim.write_text(json.dumps({"pid": pid, "at": at}) + "\n", encoding="utf-8")
    mtime = fixed_time - age
    os.utime(claim, (mtime, mtime))
    return claim


def _assert_targeted_retry_progress(hc, sender, bodies, current):
    wire = say.with_header(sender["name"], bodies[1])

    def echo(name):
        hc.views[name] = f'› <hc from="t24">{wire}</hc>\n\n{_CODEX_IDLE_EMPTY}'

    hc.on_send = echo
    assert say.retry_pending(record_id=current.stem) == 0
    assert hc.sent == [("dev-sol2", wire)]
    assert hc.keys == []
    assert record(current)["delivered"] is True


@pytest.mark.parametrize("older_state", ["queued-busy", "pending"])
def test_targeted_retry_waits_for_matching_older_instruction(v1_steering, monkeypatch, older_state):  # noqa: F811
    hc, _sender, _key, bodies, old, current = _truncated_batch(
        v1_steering, monkeypatch, older_state=older_state)
    before_list = current.read_bytes()
    assert say.retry_pending(record_id=current.stem, list_only=True) == 0
    assert current.read_bytes() == before_list and hc.sent == [] and hc.keys == []
    assert say.retry_pending(record_id=current.stem, dry_run=True) == 0
    assert current.read_bytes() == before_list and hc.sent == [] and hc.keys == []

    _assert_targeted_retry_blocked(hc, bodies, old, current)


def test_targeted_retry_waits_for_an_older_busy_claim(v1_steering, monkeypatch):  # noqa: F811
    hc, _sender, _key, bodies, old, current = _truncated_batch(v1_steering, monkeypatch)
    say_outbox._claim_path(old).write_text("busy\n", encoding="utf-8")

    _assert_targeted_retry_blocked(hc, bodies, old, current)


@pytest.mark.parametrize("age,alive", [
    (1.0, False),
    (say_composer.CLAIM_WORK_SECONDS + 1.0, True),
], ids=["young-dead-owner", "over-deadline-live-owner"])
def test_targeted_retry_skips_unresolved_stale_older_claim(
        v1_steering, monkeypatch, capsys, age, alive):  # noqa: F811
    hc, sender, _key, bodies, old, current = _truncated_batch(v1_steering, monkeypatch)
    monkeypatch.setattr(ledger, "_pid_alive", lambda pid: alive)
    claim = _write_timed_claim(old, monkeypatch, pid=4321, age=age)
    old_before = old.read_bytes()
    claim_before = claim.read_bytes()
    claim_mtime = claim.stat().st_mtime
    wire = say.with_header(sender["name"], bodies[1])

    def echo(name):
        hc.views[name] = f'› <hc from="t24">{wire}</hc>\n\n{_CODEX_IDLE_EMPTY}'

    hc.on_send = echo
    assert say.retry_pending(record_id=current.stem) == 0

    assert hc.sent == [("dev-sol2", wire)] and hc.keys == []
    output = capsys.readouterr().out
    diagnostic = f"Skipping older instruction {old.stem}: delivery claim unresolved"
    assert output.count(diagnostic) == 1
    assert output.count(old.stem) == 1
    assert old.read_bytes() == old_before
    assert claim.read_bytes() == claim_before
    assert claim.stat().st_mtime == claim_mtime
    assert record(current)["delivered"] is True


def test_targeted_retry_fresh_live_older_claim_still_blocks(v1_steering, monkeypatch, capsys):  # noqa: F811
    hc, _sender, _key, bodies, old, current = _truncated_batch(v1_steering, monkeypatch)
    monkeypatch.setattr(ledger, "_pid_alive", lambda pid: True)
    claim = _write_timed_claim(old, monkeypatch, pid=4321, age=1.0)
    old_before = old.read_bytes()
    claim_before = claim.read_bytes()
    claim_mtime = claim.stat().st_mtime

    assert say.retry_pending(record_id=current.stem) == 1

    assert hc.sent == [] and hc.keys == []
    row = record(current)
    assert say._record_state(row) == "pending"
    assert row["note"] == f"older instruction {old.stem} delivery unresolved"
    assert "Skipping older instruction" not in capsys.readouterr().out
    assert old.read_bytes() == old_before
    assert claim.read_bytes() == claim_before
    assert claim.stat().st_mtime == claim_mtime
    entries = say._scan_sender_entries(say._sender_key(hc.members["dev-lead"]))
    assert {peer.get("body") for _path, peer in entries if peer} == set(bodies)


def test_targeted_retry_uses_path_order_for_a_timestamp_tie(v1_steering, monkeypatch):  # noqa: F811
    hc, _sender, _key, bodies, old, current = _truncated_batch(v1_steering, monkeypatch)
    tied = _iso(0)
    renamed = []
    for path, wanted in ((old, "1" * 32), (current, "f" * 32)):
        row = record(path)
        row["id"] = wanted
        row["created_at"] = tied
        replacement = path.with_name(wanted + ".json")
        path.rename(replacement)
        replacement.write_text(json.dumps(row, indent=2) + "\n", encoding="utf-8")
        renamed.append(replacement)
    old, current = renamed

    _assert_targeted_retry_blocked(hc, bodies, old, current)


def test_targeted_retry_progresses_after_the_older_instruction_is_delivered(v1_steering, monkeypatch):  # noqa: F811
    hc, sender, _key, bodies, old, current = _truncated_batch(v1_steering, monkeypatch)
    say._write_state(old, "delivered", receipt="submitted")
    before = old.read_bytes()

    _assert_targeted_retry_progress(hc, sender, bodies, current)

    assert old.read_bytes() == before


@pytest.mark.parametrize("field,value", [
    ("session_id", "different-session"),
    ("task_id", "Q-9999"),
    ("target", "dev-cloud2"),
])
def test_targeted_retry_ignores_unrelated_peers(v1_steering, monkeypatch, field, value):  # noqa: F811
    hc, sender, _key, bodies, old, current = _truncated_batch(v1_steering, monkeypatch)
    row = record(old)
    row[field] = value
    old.write_text(json.dumps(row, indent=2) + "\n", encoding="utf-8")

    _assert_targeted_retry_progress(hc, sender, bodies, current)


def test_m688_aged_normal_queued_busy_progresses_once_receiver_is_idle(v1_steering, monkeypatch):  # noqa: F811
    hc, _sender, path, _body, wire = _m688_record(v1_steering, monkeypatch)
    assert "proof" not in record(path) and "receipt_evidence" not in record(path)
    hc.members["dev-sol2"]["status"] = "idle"
    hc.views["dev-sol2"] = _CODEX_IDLE_EMPTY

    def echo(name):
        hc.views[name] = f'› <hc from="t24">{wire}</hc>\n\n{_CODEX_IDLE_EMPTY}'

    hc.on_send = echo
    assert say.retry_pending() == 0
    assert hc.sent == [("dev-sol2", wire)]
    assert hc.keys == []

    row = record(path)
    assert row["delivered"] is True and row["receipt"] == "submitted"
    assert say._record_state(row) == "delivered"
    assert sum(entry.get("state") == "submitted" for entry in row["history"]) == 1

    final = path.read_bytes()
    assert say.retry_pending() == 0
    assert len(hc.sent) == 1 and hc.keys == []
    assert path.read_bytes() == final


def test_m688_queued_after_hold_uses_pending_age_expiry(v1_steering, monkeypatch):  # noqa: F811
    hc, _sender, path, _body, _wire = _m688_record(
        v1_steering, monkeypatch, queued_after_hold=True)
    hc.members["dev-sol2"]["status"] = "idle"
    hc.views["dev-sol2"] = _CODEX_IDLE_EMPTY

    assert say.retry_pending() == 0

    row = record(path)
    assert say._record_state(row) == "expired"
    assert row["note"].startswith("age ")
    assert hc.sent == [] and hc.keys == []


def test_m688_unknown_outcome_is_not_resent(v1_steering, monkeypatch):  # noqa: F811
    hc, _sender, path, _body, _wire = _m688_record(
        v1_steering, monkeypatch, state="uncertain")
    hc.members["dev-sol2"]["status"] = "idle"
    hc.views["dev-sol2"] = _CODEX_IDLE_EMPTY
    before = path.read_bytes()

    assert say.retry_pending() == 0

    assert path.read_bytes() == before
    assert say._record_state(record(path)) == "uncertain"
    assert hc.sent == [] and hc.keys == []


def test_truncated_long_batch_pointer_stays_pending_and_preserves_bodies(v1_steering, monkeypatch):  # noqa: F811
    hc = v1_steering
    sender = hc.members["dev-lead"]
    monkeypatch.setattr(hc, "own", lambda: sender)
    key = say._sender_key(sender)
    bodies = ["Earlier brief " + "x" * 350, "Cloud ended turn 17."]
    old = say._write_outbox(
        key, sender["name"], "dev-sol2", bodies[0], say.with_header(sender["name"], bodies[0]))
    say._write_state(old, "queued-busy")

    base = say._pointer_message(sender["name"], old)
    assert base is not None
    instruction_prefix = "2 queued messages. Read "
    monkeypatch.setattr(say, "POINTER_MAX_CHARS", len(base) + 3 + len(instruction_prefix))
    title = "2 queued messages. Read batch_messages in order. " + bodies[0]
    probe = say._pointer_message(sender["name"], old, title=title)
    assert probe is not None
    assert f"Long report ready {old.stem}" in probe and old.resolve().as_posix() in probe
    assert "batch_messages" not in probe

    assert say.say("sol2", bodies[1], topic="stall:cloud2") == 1

    assert hc.sent == [] and hc.keys == []
    records = say._all_records(key)
    by_body = {row.get("body"): row for row in records}
    assert set(by_body) == set(bodies)
    current = by_body[bodies[1]]
    assert current["note"] == "batch pointer too long"
    assert say._record_state(current) == "pending"
    assert say._record_state(by_body[bodies[0]]) == "queued-busy"
    assert all(say._record_state(row) in say.RETRYABLE_STATES for row in by_body.values())
    assert all(not row.get("batch_messages") and not row.get("batch_id") for row in by_body.values())


def test_long_report_pointer_keeps_prefix_title_size_and_unique_early_id():
    fixture_root = Path(__file__).resolve().parents[1] / ".hx"
    fixture_root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=fixture_root, prefix="q3269-") as root:
        first = Path(root) / ".hx" / "outbox" / "dev__lead" / ("1" * 32 + ".json")
        second = first.with_name("2" * 32 + ".json")
        one = say._pointer_message("dev-lead", first, title="same report title")
        two = say._pointer_message("dev-lead", second, title="same report title")

        assert one is not None and two is not None and one != two
        assert one.startswith(f"[team from dev-lead] Long report ready {first.stem}")
        assert "same report title" in one and first.resolve().as_posix() in one
        assert len(one) <= say.POINTER_MAX_CHARS and len(two) <= say.POINTER_MAX_CHARS


def test_long_batch_pointer_still_names_batch_messages():
    fixture_root = Path(__file__).resolve().parents[1] / ".hx"
    fixture_root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=fixture_root, prefix="q3269-") as root:
        path = Path(root) / ".hx" / "outbox" / "dev__lead" / ("3" * 32 + ".json")
        pointer = say._pointer_message(
            "dev-lead", path,
            title="2 queued messages. Read batch_messages in order. First body")

        assert pointer is not None
        assert "batch_messages" in pointer
        assert len(pointer) <= say.POINTER_MAX_CHARS
