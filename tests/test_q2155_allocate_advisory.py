"""Q-2155: allocation advisories use the safe one-shot Codex advisory path."""

from __future__ import annotations

import copy
import json
import random
import threading
import time
from pathlib import Path

import pytest

from hx import host, say
from hx.__main__ import main

STATUS = "  gpt-5.2-codex high · 91% context left"
EMPTY = f"› \n\n{STATUS}\n"
USER_DRAFT = f"› keep my exact draft\n\n{STATUS}\n"
FOREIGN_DRAFT = f'› <hc from="t8w dev-opencode">foreign note</hc>\n\n{STATUS}\n'
POPUP = f"› \n\n{STATUS}\nApprove this action?\n"
TERMINALS = {
    "lead": "t5n", "astra": "t8m", "sol1": "t8n", "sol2": "t8r",
    "cloud1": "t8p", "cloud2": "t8s", "opencode": "t8w", "astra-deep": "t8t",
}
KINDS = {
    "lead": "claude", "astra": "codex", "sol1": "codex", "sol2": "codex",
    "cloud1": "devin", "cloud2": "devin", "opencode": "opencode", "astra-deep": "codex",
}


class Incomplete(str):
    complete = False
    how = "ocr"


def member(role: str, *, status: str = "idle") -> host.Member:
    return host.Member(
        name=f"dev-{role}", team="dev", role=role, kind=KINDS[role], status=status,
        cwd="/repo", address=TERMINALS[role], session_id=f"session-{role}",
        session_reason="synthetic verified binding", focused=None, turn=4,
        created_ms=100 + len(role), pid=4000 + len(role),
    )


def events_path(tmp_path: Path) -> Path:
    return tmp_path / "state" / "fly-dev.jsonl"


def events(tmp_path: Path) -> list[dict]:
    path = events_path(tmp_path)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def append_lifecycle_event(tmp_path: Path, action: str) -> None:
    event = {
        "at": "synthetic", "action": action, "id": f"{action}-stale",
        "by": "dev-sol2", "holder": "dev-sol2", "task": "Q-2155",
        "terminal": "t8r", "session": "session-sol2",
    }
    with events_path(tmp_path).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event) + "\n")



class AllocateHc(host.HcHost):
    def __init__(self) -> None:
        super().__init__(TERMINALS["lead"])
        self.members = {f"dev-{role}": member(role) for role in TERMINALS}
        self.own_role = "lead"
        self.views = {name: EMPTY for name in self.members}
        self.transport: list[tuple[str, str]] = []
        self.checked: list[dict] = []
        self.keys: list[tuple[str, ...]] = []
        self.mode = "success"
        self.lock = threading.Lock()
        self.send_started = threading.Event()
        self.finish_send = threading.Event()
        self.tmp_path: Path | None = None

    def own(self):
        return copy.deepcopy(self.members[f"dev-{self.own_role}"])

    def info(self, name: str):
        return copy.deepcopy(self.members[name])

    def team(self, prefix: str):
        return {row["name"]: copy.deepcopy(row) for row in self.members.values() if row["name"].startswith(prefix)}

    def read(self, name: str, lines: int = 60):
        if self.mode == "identity-turn-change":
            self.members[name]["turn"] += 1
            self.mode = "raced"
        elif self.mode == "identity-created-change":
            self.members[name]["created_ms"] += 1
            self.mode = "raced"
        elif self.mode == "identity-pid-change":
            self.members[name]["pid"] += 1
            self.mode = "raced"
        elif self.mode == "identity-session-change":
            self.members[name]["session_id"] = "session-replaced"
            self.mode = "raced"
        return self.views[name]

    def send_checked(self, name: str, text: str, **kwargs):
        with self.lock:
            if self.mode == "slow":
                self.send_started.set()
                self.finish_send.wait(2.0)
            current = self.members[name]
            self.checked.append({key: value for key, value in kwargs.items() if key != "expected_member"})
            if self.mode == "race-status-in-send":
                current["status"] = "working"
                self.mode = "raced"
            elif self.mode == "identity-created-in-send":
                current["created_ms"] += 1
                self.mode = "raced"
            expected = kwargs.get("expected_member")
            if expected is not None and (
                not host._same_bound_member(expected, current)
                or current.get("turn") != expected.get("turn")
                or current.get("status") != expected.get("status")
            ):
                raise host.SendNotAttempted("receiver changed before conditional send")
            wanted = kwargs.get("if_status")
            if wanted is not None and current["status"] != wanted:
                return host.SendResult(started=False, status=current["status"], turn=None,
                                       ended=False, reason="status_mismatch")
            self.transport.append((name, text))
            if self.mode == "ambiguous":
                return host.SendResult(started=None, status="idle", turn=None, ended=False, reason=None)
            current["turn"] += 1
            current["status"] = "working"
            if self.mode == "lifecycle-in-send" and self.tmp_path is not None:
                append_lifecycle_event(self.tmp_path, "claim")
                self.mode = "raced"
            return host.SendResult(started=True, status="working", turn=4, ended=False, reason=None)

    def press(self, member, *keys: str) -> bool:
        self.keys.append(tuple(keys))
        return True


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


def allocate_cli() -> int:
    return main(["fly", "allocate", "pod2"])


def actions(tmp_path: Path) -> list[str]:
    return [event["action"] for event in events(tmp_path)]


def test_busy_sol2_empty_composer_gets_no_allocate_transport(hc, tmp_path):
    hc.members["dev-sol2"]["status"] = "working"
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []
    assert hc.views["dev-sol2"] == EMPTY
    assert "allocate-notice-unsent" in actions(tmp_path)


def test_busy_sol2_existing_draft_is_preserved_byte_for_byte(hc, tmp_path):
    hc.members["dev-sol2"]["status"] = "working"
    hc.views["dev-sol2"] = USER_DRAFT
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []
    assert hc.views["dev-sol2"] == USER_DRAFT


@pytest.mark.parametrize("view", [USER_DRAFT, FOREIGN_DRAFT, POPUP, Incomplete(EMPTY)])
def test_idle_occupied_ambiguous_or_popup_composer_gets_no_transport(hc, tmp_path, view):
    hc.views["dev-sol2"] = view
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []
    assert hc.views["dev-sol2"] == view


@pytest.mark.parametrize("mode", [
    "identity-turn-change", "identity-created-change", "identity-pid-change", "identity-session-change",
    "race-status-in-send", "identity-created-in-send",
])
def test_receiver_generation_pid_session_turn_or_status_race_gets_no_transport(hc, tmp_path, mode):
    hc.mode = mode
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []
    assert "allocate-notice-unsent" in actions(tmp_path)


def test_positive_idle_allocate_is_one_conditional_send_without_keys(hc, tmp_path):
    assert allocate_cli() == 0
    assert hc.transport == [("dev-sol2", "ALLOCATE opencode pod2")]
    assert hc.checked == [{"if_status": "idle"}]
    assert hc.keys == []
    assert "allocate-notice-delivered" in actions(tmp_path)


def test_busy_unsent_retry_after_fresh_idle_proof_delivers_exactly_once(hc, tmp_path):
    hc.members["dev-sol2"]["status"] = "working"
    assert allocate_cli() == 1
    assert hc.transport == []
    hc.members["dev-sol2"]["status"] = "idle"
    assert allocate_cli() == 0
    assert len(hc.transport) == 1
    assert hc.checked == [{"if_status": "idle"}]
    assert actions(tmp_path).count("allocate-notice-delivered") == 1
    assert actions(tmp_path).count("allocate-notice-intent") == 1


def test_ambiguous_transport_is_uncertain_and_never_replayed(hc, tmp_path):
    hc.mode = "ambiguous"
    assert allocate_cli() == 1
    assert len(hc.transport) == 1
    assert "allocate-notice-uncertain" in actions(tmp_path)
    assert allocate_cli() == 1
    assert len(hc.transport) == 1
    assert actions(tmp_path).count("allocate-notice-uncertain") == 1


def test_lifecycle_claim_during_transport_is_uncertain_and_never_replayed(hc, tmp_path):
    hc.mode = "lifecycle-in-send"
    assert allocate_cli() == 1
    assert len(hc.transport) == 1
    assert "allocate-notice-uncertain" in actions(tmp_path)
    assert allocate_cli() == 1
    assert len(hc.transport) == 1


def test_claimed_allocation_notice_is_stale_and_not_sent(hc, tmp_path):
    hc.members["dev-sol2"]["status"] = "working"
    assert allocate_cli() == 1
    assert hc.transport == []
    append_lifecycle_event(tmp_path, "claim")
    hc.members["dev-sol2"]["status"] = "idle"
    assert allocate_cli() == 1
    assert hc.transport == []


def test_replacement_allocator_cannot_retry_same_lifecycle(hc, tmp_path):
    hc.members["dev-sol2"]["status"] = "working"
    assert allocate_cli() == 1
    hc.members["dev-lead"]["session_id"] = "session-replaced-lead"
    hc.members["dev-sol2"]["status"] = "idle"
    assert allocate_cli() == 1
    assert hc.transport == []


def test_concurrent_allocate_has_at_most_one_transport_and_one_delivered_notice(hc, tmp_path):
    hc.mode = "slow"
    first = threading.Thread(target=lambda: setattr(hc, "first_result", allocate_cli()))
    second = threading.Thread(target=lambda: setattr(hc, "second_result", allocate_cli()))
    first.start()
    assert hc.send_started.wait(2.0)
    second.start()
    time.sleep(0.05)
    hc.finish_send.set()
    first.join(2.0)
    second.join(2.0)
    assert not first.is_alive() and not second.is_alive()
    assert hc.first_result == 0
    assert hc.second_result in {0, 1}
    assert len(hc.transport) == 1
    assert actions(tmp_path).count("allocate-notice-delivered") == 1
    assert actions(tmp_path).count("allocate-notice-intent") == 1
    assert actions(tmp_path).count("allocate") == 1


@pytest.mark.parametrize(("field", "value"), [("created_ms", None), ("pid", None), ("session_id", None), ("pid", 0)])
def test_initially_unverified_receiver_binding_gets_no_transport(hc, tmp_path, field, value):
    hc.members["dev-sol2"][field] = value
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []


def test_unavailable_delivery_admission_gets_no_transport(hc, tmp_path, monkeypatch):
    monkeypatch.setattr(say, "_admit_delivery", lambda *args, **kwargs: (False, "admission unavailable: synthetic"))
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []
    assert "allocate-notice-unsent" in actions(tmp_path)


def test_busy_allocate_deferral_does_not_block_later_ordinary_delivery(hc, tmp_path):
    hc.members["dev-sol2"]["status"] = "working"
    assert allocate_cli() == 1
    assert hc.transport == []
    hc.members["dev-sol2"]["status"] = "idle"
    assert say.say("sol2", "[team from dev-lead] ordinary follow-up") == 0
    assert hc.transport == [("dev-sol2", "[team from dev-lead] ordinary follow-up")]
    assert hc.keys == []


def test_replacement_allocator_generation_cannot_retry_same_lifecycle(hc, tmp_path):
    hc.members["dev-sol2"]["status"] = "working"
    assert allocate_cli() == 1
    hc.members["dev-lead"]["pid"] += 1
    hc.members["dev-sol2"]["status"] = "idle"
    assert allocate_cli() == 1
    assert hc.transport == []
def test_replacement_between_allocate_binding_and_advisory_resolution(hc, tmp_path, monkeypatch):
    original = say.notify_advisory
    def replaced(*args, **kwargs):
        hc.members['dev-sol2']['pid'] += 1
        return original(*args, **kwargs)
    monkeypatch.setattr(say, 'notify_advisory', replaced)
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []
    assert 'allocate-notice-unsent' in actions(tmp_path)

@pytest.mark.parametrize('change', ['replacement', 'turn', 'status'])
def test_initial_cli_roster_change_gets_no_transport(hc, tmp_path, monkeypatch, change):
    original_team = hc.team
    count = 0
    def changing_team(prefix):
        nonlocal count
        result = original_team(prefix)
        count += 1
        if count == 1:
            receiver = hc.members['dev-sol2']
            if change == 'replacement':
                receiver.update(pid=8888, created_ms=9999, address='t999', session_id='new')
            elif change == 'turn':
                receiver['turn'] += 1
            else:
                receiver['status'] = 'working'
        return result
    monkeypatch.setattr(hc, 'team', changing_team)
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []
    assert 'allocate-notice-unsent' in actions(tmp_path)


def test_idle_placeholder_composer_counts_as_empty_for_allocate(hc, tmp_path):
    hc.views["dev-sol2"] = f"› Ask Codex to do anything\n\n{STATUS}\n"
    assert allocate_cli() == 0
    assert hc.transport == [("dev-sol2", "ALLOCATE opencode pod2")]
    assert hc.keys == []


@pytest.mark.parametrize("view", [
    f"› Please keep my unfinished draft\n › Ask Codex to do anything\n\n{STATUS}\n",
    f"› Please keep my unfinished draft\n› Ask Codex to do anything\n\n{STATUS}\n",
    f"  › Ask Codex to do anything\n\n{STATUS}\n",
])
def test_draft_ending_in_placeholder_text_gets_no_allocate_transport(hc, tmp_path, view):
    hc.views["dev-sol2"] = view
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []


def test_accepted_ambiguity_history_above_placeholder_counts_as_empty(hc, tmp_path):
    # Indistinguishable from a draft with a blank line ending in the placeholder
    # text; accepted on 20 Dec (see host._codex_placeholder_only).
    hc.views["dev-sol2"] = f"› earlier message in history\n\n› Ask Codex to do anything\n\n{STATUS}\n"
    assert allocate_cli() == 0
    assert hc.transport == [("dev-sol2", "ALLOCATE opencode pod2")]



def write_events(tmp_path: Path, rows: list[dict]) -> None:
    events_path(tmp_path).write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def production_uncertain_receipt(hc, tmp_path: Path) -> tuple[dict, dict]:
    """A real conditional transport receipt whose outcome append is absent."""
    assert allocate_cli() == 0
    rows = events(tmp_path)
    assert len(hc.transport) == 1
    assert any(row["action"] == "allocate-transport-receipt" for row in rows)
    write_events(tmp_path, [row for row in rows if row["action"] != "allocate-notice-delivered"])
    rows = events(tmp_path)
    intent = next(row for row in rows if row["action"] == "allocate-notice-intent")
    receipt = next(row for row in rows if row["action"] == "allocate-transport-receipt")
    return intent, receipt


def allocate_cli_proof(notice: str, pod: str = "pod2") -> int:
    return main(["fly", "allocate", pod, "--notice-proof", f"notice-receipt:{notice}"])


def write_raw_events(tmp_path: Path, rows: list[dict | str]) -> None:
    lines = []
    for row in rows:
        lines.append(row if isinstance(row, str) else json.dumps(row))
    events_path(tmp_path).write_text("".join(line + "\n" for line in lines), encoding="utf-8")


def other_hex(value: str) -> str:
    return "0" * 32 if value != "0" * 32 else "1" * 32


def mutate_field(row: dict, field: str, mode: str) -> None:
    if mode == "absent":
        row.pop(field, None)
    elif mode == "null":
        row[field] = None
    else:
        row[field] = other_hex(str(row.get(field) or ""))


def second_attempt_crash_rows(hc, tmp_path: Path) -> tuple[list[dict], dict]:
    hc.mode = "race-status-in-send"
    assert allocate_cli() == 1
    hc.members["dev-sol2"]["status"] = "idle"
    assert allocate_cli() == 0
    rows = events(tmp_path)
    assert actions(tmp_path).count("allocate-transport-attempt") == 2
    write_events(tmp_path, [row for row in rows if row["action"] not in {
        "allocate-notice-delivered", "allocate-transport-receipt",
    }])
    rows = events(tmp_path)
    intent = next(row for row in rows if row["action"] == "allocate-notice-intent")
    return rows, intent


def first_refused_rows(hc, tmp_path: Path) -> tuple[list[dict], dict, dict, dict]:
    hc.mode = "race-status-in-send"
    assert allocate_cli() == 1
    rows = events(tmp_path)
    intent = next(row for row in rows if row["action"] == "allocate-notice-intent")
    attempt = next(row for row in rows if row["action"] == "allocate-transport-attempt")
    unsent = next(row for row in rows if row["action"] == "allocate-notice-unsent")
    assert hc.transport == []
    return rows, intent, attempt, unsent


def receipt_for_attempt(attempt: dict, receipt_id: str = "b" * 32) -> dict:
    receipt = copy.deepcopy(attempt)
    receipt.update({
        "action": "allocate-transport-receipt",
        "id": receipt_id,
        "recipient_turn_after": attempt["recipient_turn_before"] + 1,
        "recipient_status_after": "working",
        "attempt": attempt["id"],
    })
    return receipt


def assert_allocate_holds_same_and_cross(hc, tmp_path: Path, before: bytes, transport_count: int) -> None:
    assert allocate_cli() == 1
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == transport_count
    assert hc.keys == []
    assert main(["fly", "allocate", "pod1"]) == 1
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == transport_count
    assert hc.keys == []


def test_q2255_normal_cli_receipt_recovers_exactly_once_without_transport_or_keys(hc, tmp_path):
    intent, _receipt = production_uncertain_receipt(hc, tmp_path)
    transport_before = list(hc.transport)

    assert allocate_cli_proof(intent["id"]) == 0
    assert actions(tmp_path).count("allocate-notice-delivered") == 1
    assert actions(tmp_path).count("allocate-transport-receipt") == 1
    assert hc.transport == transport_before
    assert hc.keys == []

    assert allocate_cli_proof(intent["id"]) == 0
    assert actions(tmp_path).count("allocate-notice-delivered") == 1
    assert actions(tmp_path).count("allocate-transport-receipt") == 1
    assert hc.transport == transport_before
    assert hc.keys == []

    assert actions(tmp_path).count("claim") == 0
    hc.own_role = "sol2"
    assert main(["fly", "claim", "Q-2255"]) == 0
    assert actions(tmp_path).count("claim") == 1
    assert hc.transport == transport_before
    assert hc.keys == []


@pytest.mark.parametrize(("field", "value"), [
    ("lifecycle", "0" * 32),
    ("notice", "1" * 32),
    ("team", "ops"),
    ("target", "sol1"),
    ("text", "ALLOCATE opencode pod1"),
    ("team", "ops"),
    ("sender_name", "dev-astra"),
    ("sender_role", "astra"),
    ("sender_address", "t999"),
    ("sender_session", "session-replaced"),
    ("sender_created_ms", 9999),
    ("sender_pid", 9999),
    ("sender_team", "ops"),
    ("recipient_name", "dev-sol1"),
    ("recipient_team", "ops"),
    ("recipient_kind", "opencode"),
    ("recipient_address", "t999"),
    ("recipient_session", "session-replaced"),
    ("recipient_created_ms", 9999),
    ("recipient_pid", 9999),
    ("recipient_turn_after", 4),
    ("authority", "forged-advisory"),
    ("transport", "forged-transport"),
    ("attempt", "2" * 32),
])
def test_q2255_receipt_binding_mismatch_rejects_without_mutation_or_replay(hc, tmp_path, field, value):
    intent, _receipt = production_uncertain_receipt(hc, tmp_path)
    rows = events(tmp_path)
    receipt_row = next(row for row in rows if row["action"] == "allocate-transport-receipt")
    receipt_row[field] = value
    write_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()

    assert allocate_cli_proof(intent["id"]) == 1
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == 1
    assert hc.keys == []
    assert "allocate-notice-delivered" not in actions(tmp_path)


@pytest.mark.parametrize("corruption", ["missing-sender-pid", "extra-field"])
def test_q2255_malformed_receipt_rejects_without_mutation(hc, tmp_path, corruption):
    intent, _receipt = production_uncertain_receipt(hc, tmp_path)
    rows = events(tmp_path)
    receipt_row = next(row for row in rows if row["action"] == "allocate-transport-receipt")
    if corruption == "missing-sender-pid":
        receipt_row.pop("sender_pid")
    else:
        receipt_row["verified"] = True
    write_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()

    assert allocate_cli_proof(intent["id"]) == 1
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == 1
    assert "allocate-notice-delivered" not in actions(tmp_path)


def test_q2255_bare_id_forged_json_and_malformed_receipt_reference_reject(hc, tmp_path):
    intent, _receipt = production_uncertain_receipt(hc, tmp_path)
    before = events_path(tmp_path).read_bytes()
    bad_proofs = [
        intent["id"],
        "notice-receipt:not-a-receipt",
        '{"verified":true}',
        "verified:true",
    ]
    for proof in bad_proofs:
        assert main(["fly", "allocate", "pod2", "--notice-proof", proof]) == 1
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == 1
    assert hc.keys == []


def test_q2255_unknown_or_pending_transport_has_no_receipt_authority(hc, tmp_path, capsys):
    hc.mode = "ambiguous"
    assert allocate_cli() == 1
    rows = events(tmp_path)
    intent = next(row for row in rows if row["action"] == "allocate-notice-intent")
    assert any(row["action"] == "allocate-transport-attempt" for row in rows)
    assert not any(row["action"] == "allocate-transport-receipt" for row in rows)
    before = events_path(tmp_path).read_bytes()
    capsys.readouterr()

    assert allocate_cli_proof(intent["id"]) == 1
    err = capsys.readouterr().err
    assert "cannot establish" in err and "delivered proof" in err
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == 1
    assert hc.keys == []


@pytest.mark.parametrize("different_id", [False, True])
def test_q2255_duplicated_receipt_is_ambiguous_and_rejected(hc, tmp_path, different_id):
    intent, receipt = production_uncertain_receipt(hc, tmp_path)
    rows = events(tmp_path)
    duplicate = copy.deepcopy(receipt)
    if different_id:
        duplicate["id"] = "2" * 32
    rows.append(duplicate)
    write_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()

    assert allocate_cli_proof(intent["id"]) == 1
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == 1
    assert "allocate-notice-delivered" not in actions(tmp_path)


def test_q2255_stale_lifecycle_or_other_pod_cannot_use_receipt(hc, tmp_path):
    intent, _receipt = production_uncertain_receipt(hc, tmp_path)
    append_lifecycle_event(tmp_path, "claim")
    before = events_path(tmp_path).read_bytes()
    assert allocate_cli_proof(intent["id"]) == 1
    assert events_path(tmp_path).read_bytes() == before

    rows = events(tmp_path)
    write_events(tmp_path, [row for row in rows if row["action"] != "claim"])
    before = events_path(tmp_path).read_bytes()
    assert allocate_cli_proof(intent["id"], pod="pod1") == 1
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == 1


def test_q2255_prior_receipt_cannot_be_reused_for_later_notice(hc, tmp_path):
    intent, _receipt = production_uncertain_receipt(hc, tmp_path)
    rows = events(tmp_path)
    allocation = next(row for row in rows if row["action"] == "allocate")
    second_lifecycle = "3" * 32
    second_notice = "4" * 32
    second_allocation = dict(allocation, id=second_lifecycle)
    second_intent = dict(intent, id=second_notice, lifecycle=second_lifecycle)
    rows.extend([second_allocation, second_intent])
    write_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()

    assert allocate_cli_proof(intent["id"]) == 1
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == 1


def test_q2255_replacement_allocator_identity_cannot_reconcile_valid_receipt(hc, tmp_path):
    intent, _receipt = production_uncertain_receipt(hc, tmp_path)
    hc.members["dev-lead"]["session_id"] = "session-replaced-lead"
    before = events_path(tmp_path).read_bytes()

    assert allocate_cli_proof(intent["id"]) == 1
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == 1


def test_q2255_concurrent_reconciliation_appends_one_delivered_without_replay(hc, tmp_path):
    intent, _receipt = production_uncertain_receipt(hc, tmp_path)
    results = []

    def run():
        results.append(allocate_cli_proof(intent["id"]))

    first = threading.Thread(target=run)
    second = threading.Thread(target=run)
    first.start()
    second.start()
    first.join(2.0)
    second.join(2.0)
    assert not first.is_alive() and not second.is_alive()
    assert len(results) == 2
    assert results == [0, 0]
    assert actions(tmp_path).count("allocate-notice-delivered") == 1
    assert len(hc.transport) == 1
    assert hc.keys == []


def test_q2255_receipt_conflicts_with_terminal_uncertain_outcome_and_is_rejected(hc, tmp_path):
    intent, _receipt = production_uncertain_receipt(hc, tmp_path)
    rows = events(tmp_path)
    rows.append({
        "at": "synthetic", "action": "allocate-notice-uncertain",
        "lifecycle": intent["lifecycle"], "notice": intent["id"], "reason": "contradictory outcome",
    })
    write_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()

    assert allocate_cli_proof(intent["id"]) == 1
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == 1
    assert actions(tmp_path).count("allocate-notice-delivered") == 0


def test_q2255_prior_refused_attempt_does_not_invalidate_later_crash_receipt(hc, tmp_path):
    hc.mode = "race-status-in-send"
    assert allocate_cli() == 1
    hc.members["dev-sol2"]["status"] = "idle"
    assert allocate_cli() == 0
    rows = events(tmp_path)
    assert len(hc.transport) == 1
    assert actions(tmp_path).count("allocate-notice-unsent") == 1
    assert actions(tmp_path).count("allocate-transport-attempt") == 2
    intent = next(row for row in rows if row["action"] == "allocate-notice-intent")
    write_events(tmp_path, [row for row in rows if row["action"] != "allocate-notice-delivered"])
    before = events_path(tmp_path).read_bytes()

    assert allocate_cli_proof(intent["id"]) == 0
    assert actions(tmp_path).count("allocate-notice-delivered") == 1
    assert len(hc.transport) == 1
    assert events_path(tmp_path).read_bytes() != before


@pytest.mark.parametrize("field", ["created_ms", "pid"])
def test_q2255_replacement_allocator_generation_cannot_reconcile_valid_receipt(hc, tmp_path, field):
    intent, _receipt = production_uncertain_receipt(hc, tmp_path)
    hc.members["dev-lead"][field] += 1
    before = events_path(tmp_path).read_bytes()

    assert allocate_cli_proof(intent["id"]) == 1
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == 1


def test_q2255_replacement_allocator_role_cannot_reconcile_valid_receipt(hc, tmp_path):
    intent, _receipt = production_uncertain_receipt(hc, tmp_path)
    hc.members["dev-lead"]["role"] = "astra"
    before = events_path(tmp_path).read_bytes()

    assert allocate_cli_proof(intent["id"]) == 1
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == 1


def test_q2255_receipt_with_missing_or_binding_mismatched_attempt_is_rejected(hc, tmp_path):
    intent, _receipt = production_uncertain_receipt(hc, tmp_path)
    rows = events(tmp_path)
    receipt = next(row for row in rows if row["action"] == "allocate-transport-receipt")
    attempt = next(row for row in rows if row["action"] == "allocate-transport-attempt"
                   and row["id"] == receipt["attempt"])
    attempt["recipient_pid"] += 1
    write_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()

    assert allocate_cli_proof(intent["id"]) == 1
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == 1

    rows = [row for row in rows if row["action"] != "allocate-transport-attempt"]
    write_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()
    assert allocate_cli_proof(intent["id"]) == 1
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == 1


def test_q2255_state_change_during_reconciliation_reread_is_fail_closed(hc, tmp_path, monkeypatch):
    intent, _receipt = production_uncertain_receipt(hc, tmp_path)
    original = host.verify_notice_receipt

    def race_lifecycle(proof, open_intent):
        append_lifecycle_event(tmp_path, "claim")
        return original(proof, open_intent)

    monkeypatch.setattr(host, "verify_notice_receipt", race_lifecycle)
    assert allocate_cli_proof(intent["id"]) == 1
    assert actions(tmp_path).count("allocate-notice-delivered") == 0
    assert len(hc.transport) == 1
    assert actions(tmp_path).count("claim") == 1


def test_q2255_pending_before_transport_has_no_receipt_authority(hc, tmp_path, capsys):
    hc.members["dev-sol2"]["status"] = "working"
    assert allocate_cli() == 1
    rows = events(tmp_path)
    intent = next(row for row in rows if row["action"] == "allocate-notice-intent")
    assert not any(row["action"] == "allocate-transport-receipt" for row in rows)
    assert not any(row["action"] == "allocate-transport-attempt" for row in rows)
    before = events_path(tmp_path).read_bytes()
    capsys.readouterr()

    assert allocate_cli_proof(intent["id"]) == 1
    err = capsys.readouterr().err
    assert "cannot establish" in err and "delivered proof" in err
    assert events_path(tmp_path).read_bytes() == before
    assert hc.transport == []
    assert hc.keys == []


def test_q2255_duplicate_intent_in_receipt_lifecycle_is_ambiguous_and_rejected(hc, tmp_path):
    intent, _receipt = production_uncertain_receipt(hc, tmp_path)
    rows = events(tmp_path)
    duplicate = dict(intent, id="5" * 32)
    rows.insert(1, duplicate)
    write_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()

    assert allocate_cli_proof(intent["id"]) == 1
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == 1


def test_q2255_foreign_receipt_in_same_lifecycle_is_conflicting_and_rejected(hc, tmp_path):
    intent, receipt = production_uncertain_receipt(hc, tmp_path)
    rows = events(tmp_path)
    foreign = copy.deepcopy(receipt)
    foreign["id"] = "6" * 32
    foreign["notice"] = "7" * 32
    rows.append(foreign)
    write_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()

    assert allocate_cli_proof(intent["id"]) == 1
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == 1


def test_q2255_attempt_after_receipt_is_conflicting_and_rejected(hc, tmp_path):
    intent, receipt = production_uncertain_receipt(hc, tmp_path)
    rows = events(tmp_path)
    attempt = next(row for row in rows if row["action"] == "allocate-transport-attempt"
                   and row["id"] == receipt["attempt"])
    later = dict(attempt, id="8" * 32)
    rows.append(later)
    write_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()

    assert allocate_cli_proof(intent["id"]) == 1
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == 1


def test_q2255_prior_attempt_without_positive_unsent_is_ambiguous_and_rejected(hc, tmp_path):
    intent, receipt = production_uncertain_receipt(hc, tmp_path)
    rows = events(tmp_path)
    attempt_index = next(index for index, row in enumerate(rows)
                         if row["action"] == "allocate-transport-attempt"
                         and row["id"] == receipt["attempt"])
    prior = dict(rows[attempt_index], id="9" * 32)
    rows.insert(attempt_index, prior)
    write_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()

    assert allocate_cli_proof(intent["id"]) == 1
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == 1


@pytest.mark.parametrize("remove_receipt", [False, True])
def test_q2262_no_proof_crash_after_later_attempt_or_receipt_never_replays(hc, tmp_path, remove_receipt):
    hc.mode = "race-status-in-send"
    assert allocate_cli() == 1
    hc.members["dev-sol2"]["status"] = "idle"
    assert allocate_cli() == 0
    assert len(hc.transport) == 1
    rows = events(tmp_path)
    assert actions(tmp_path).count("allocate-notice-unsent") == 1
    assert actions(tmp_path).count("allocate-transport-attempt") == 2
    rejected = {"allocate-notice-delivered"}
    if remove_receipt:
        rejected.add("allocate-transport-receipt")
    write_events(tmp_path, [row for row in rows if row["action"] not in rejected])
    before = events_path(tmp_path).read_bytes()

    for _ in range(2):
        assert allocate_cli() == 1
        assert events_path(tmp_path).read_bytes() == before
        assert len(hc.transport) == 1
        assert hc.keys == []
        assert actions(tmp_path).count("allocate-notice-intent") == 1

    intent_id = next(row["id"] for row in rows if row["action"] == "allocate-notice-intent")
    wrong_notice = "0" * 32 if intent_id != "0" * 32 else "1" * 32
    assert allocate_cli_proof(wrong_notice) == 1
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == 1
    assert hc.keys == []

    assert main(["fly", "allocate", "pod1"]) == 1
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == 1
    assert hc.keys == []
    assert actions(tmp_path).count("allocate-notice-intent") == 1

    intent = next(row for row in rows if row["action"] == "allocate-notice-intent")
    if remove_receipt:
        assert allocate_cli_proof(intent["id"]) == 1
        assert events_path(tmp_path).read_bytes() == before
    else:
        assert allocate_cli_proof(intent["id"]) == 0
        assert actions(tmp_path).count("allocate-notice-delivered") == 1
        assert allocate_cli() == 0
        assert actions(tmp_path).count("allocate-notice-delivered") == 1
    assert len(hc.transport) == 1
    assert hc.keys == []


def test_q2262_unsent_after_uncertain_is_conflicting_and_not_retryable(hc, tmp_path):
    hc.members["dev-sol2"]["status"] = "working"
    assert allocate_cli() == 1
    rows = events(tmp_path)
    unsent = next(row for row in rows if row["action"] == "allocate-notice-unsent")
    intent = next(row for row in rows if row["action"] == "allocate-notice-intent")
    uncertain = dict(unsent, action="allocate-notice-uncertain", reason="synthetic conflicting outcome")
    rows = [row for row in rows if row["action"] != "allocate-notice-unsent"]
    insert_at = next(index for index, row in enumerate(rows) if row["action"] == "allocate-notice-intent") + 1
    rows[insert_at:insert_at] = [uncertain, unsent]
    write_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()
    assert intent["id"] == unsent["notice"]

    assert allocate_cli() == 1
    assert events_path(tmp_path).read_bytes() == before
    assert hc.transport == []
    assert hc.keys == []
    assert actions(tmp_path).count("allocate-notice-unsent") == 1


def test_q2262_mismatched_unsent_notice_does_not_authorize_retry(hc, tmp_path):
    hc.mode = "race-status-in-send"
    assert allocate_cli() == 1
    rows = events(tmp_path)
    unsent = next(row for row in rows if row["action"] == "allocate-notice-unsent")
    unsent["notice"] = "0" * 32 if unsent["notice"] != "0" * 32 else "1" * 32
    write_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()
    hc.members["dev-sol2"]["status"] = "idle"

    assert allocate_cli() == 1
    assert events_path(tmp_path).read_bytes() == before
    assert hc.transport == []
    assert hc.keys == []


def test_q2262_duplicate_intent_makes_unsent_retry_ambiguous(hc, tmp_path):
    hc.members["dev-sol2"]["status"] = "working"
    assert allocate_cli() == 1
    rows = events(tmp_path)
    intent = next(row for row in rows if row["action"] == "allocate-notice-intent")
    duplicate = dict(intent, id="0" * 32 if intent["id"] != "0" * 32 else "1" * 32)
    unsent_index = next(index for index, row in enumerate(rows)
                        if row["action"] == "allocate-notice-unsent")
    rows.insert(unsent_index, duplicate)
    write_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()
    hc.members["dev-sol2"]["status"] = "idle"

    assert allocate_cli() == 1
    assert events_path(tmp_path).read_bytes() == before
    assert hc.transport == []
    assert hc.keys == []


def test_q2262_positive_unsent_after_last_attempt_still_allows_one_safe_retry(hc, tmp_path):
    hc.mode = "race-status-in-send"
    assert allocate_cli() == 1
    hc.members["dev-sol2"]["status"] = "idle"

    assert allocate_cli() == 0
    assert len(hc.transport) == 1
    assert hc.keys == []
    assert actions(tmp_path).count("allocate-notice-unsent") == 1
    assert actions(tmp_path).count("allocate-transport-attempt") == 2
    assert actions(tmp_path).count("allocate-notice-delivered") == 1


def test_q2262_valid_receipt_recovery_after_unsent_retry_is_repeatedly_idempotent(hc, tmp_path):
    hc.mode = "race-status-in-send"
    assert allocate_cli() == 1
    hc.members["dev-sol2"]["status"] = "idle"
    assert allocate_cli() == 0
    rows = events(tmp_path)
    intent = next(row for row in rows if row["action"] == "allocate-notice-intent")
    write_events(tmp_path, [row for row in rows if row["action"] != "allocate-notice-delivered"])
    transport_before = list(hc.transport)

    results = []

    def recover():
        results.append(allocate_cli_proof(intent["id"]))

    threads = [threading.Thread(target=recover) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(2.0)
    assert not any(thread.is_alive() for thread in threads)
    assert sorted(results) == [0, 0]
    assert allocate_cli_proof(intent["id"]) == 0
    assert actions(tmp_path).count("allocate-notice-delivered") == 1
    assert hc.transport == transport_before
    assert hc.keys == []


@pytest.mark.parametrize("allocation_insert", [1, 2, 3])
def test_q2262_receipt_rejects_noncausal_allocation_chronology(hc, tmp_path, allocation_insert):
    intent, _receipt = production_uncertain_receipt(hc, tmp_path)
    rows = events(tmp_path)
    allocation = next(row for row in rows if row["action"] == "allocate")
    rows = [row for row in rows if row["action"] != "allocate"]
    rows.insert(allocation_insert, allocation)
    write_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()

    assert allocate_cli_proof(intent["id"]) == 1
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == 1
    assert "allocate-notice-delivered" not in actions(tmp_path)


@pytest.mark.parametrize("nested", [False, True])
def test_q2262_duplicate_json_keys_corrupt_lifecycle_log_without_echo(hc, tmp_path, capsys, nested):
    intent, _receipt = production_uncertain_receipt(hc, tmp_path)
    rows = events(tmp_path)
    if nested:
        target = next(row for row in rows if row["action"] == "allocate-notice-intent")
        encoded = json.dumps(target)
        duplicate = (
            '"details": {"lifecycle": "secret-marker", "lifecycle": "'
            + target["lifecycle"] + '"}, '
        )
        raw = encoded[0] + duplicate + encoded[1:]
        rows = [raw if row is target else row for row in rows]
    else:
        target = next(row for row in rows if row["action"] == "allocate-transport-receipt")
        encoded = json.dumps(target)
        raw = encoded[0] + '"lifecycle": "secret-marker", ' + encoded[1:]
        rows = [raw if row is target else row for row in rows]
    write_raw_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()
    capsys.readouterr()

    assert allocate_cli_proof(intent["id"]) == 1
    err = capsys.readouterr().err
    assert "duplicate key" in err
    assert "secret-marker" not in err
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == 1
    assert hc.keys == []
    assert "allocate-notice-delivered" not in actions(tmp_path)


def test_q2262_clean_legacy_nested_intent_metadata_does_not_block_valid_receipt(hc, tmp_path):
    intent, _receipt = production_uncertain_receipt(hc, tmp_path)
    rows = events(tmp_path)
    target = next(row for row in rows if row["action"] == "allocate-notice-intent")
    target["details"] = {"legacy": {"nested": ["clean"]}}
    write_events(tmp_path, rows)

    assert allocate_cli_proof(intent["id"]) == 0
    assert actions(tmp_path).count("allocate-notice-delivered") == 1
    assert len(hc.transport) == 1
    assert hc.keys == []


@pytest.mark.parametrize("position", ["latest", "intervening"])
@pytest.mark.parametrize("mode", ["absent", "null", "wrong"])
def test_q2263_unsent_outcome_requires_exact_notice_binding(hc, tmp_path, position, mode):
    rows, _intent = second_attempt_crash_rows(hc, tmp_path)
    original_unsent = copy.deepcopy(next(row for row in rows if row["action"] == "allocate-notice-unsent"))
    if position == "intervening":
        first_unsent = next(row for row in rows if row["action"] == "allocate-notice-unsent")
        mutate_field(first_unsent, "notice", mode)
        rows.append(original_unsent)
    else:
        latest_unsent = copy.deepcopy(original_unsent)
        mutate_field(latest_unsent, "notice", mode)
        rows.append(latest_unsent)
    write_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()

    assert_allocate_holds_same_and_cross(hc, tmp_path, before, 1)


@pytest.mark.parametrize(("shape", "target", "mode"), [
    ("attempt", "attempt", "absent"),
    ("attempt", "attempt", "null"),
    ("attempt", "attempt", "wrong"),
    ("pair", "attempt", "absent"),
    ("pair", "receipt", "absent"),
    ("pair", "both", "absent"),
    ("pair", "attempt", "null"),
    ("pair", "receipt", "null"),
    ("pair", "both", "null"),
    ("pair", "attempt", "wrong"),
    ("pair", "receipt", "wrong"),
    ("pair", "both", "wrong"),
])
def test_q2263_related_transport_requires_exact_lifecycle_binding(hc, tmp_path, shape, target, mode):
    rows, intent, attempt, _unsent = first_refused_rows(hc, tmp_path)
    second_attempt = copy.deepcopy(attempt)
    second_attempt["id"] = other_hex(attempt["id"])
    second_attempt["notice"] = intent["id"]
    receipt = receipt_for_attempt(second_attempt)
    if target in {"attempt", "both"}:
        mutate_field(second_attempt, "lifecycle", mode)
    if target in {"receipt", "both"}:
        mutate_field(receipt, "lifecycle", mode)
    rows.append(second_attempt)
    if shape == "pair":
        rows.append(receipt)
    write_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()
    hc.members["dev-sol2"]["status"] = "idle"

    assert_allocate_holds_same_and_cross(hc, tmp_path, before, 0)


def test_q2263_forged_positive_outcome_does_not_hide_malformed_related_transport(hc, tmp_path):
    rows, intent, attempt, unsent = first_refused_rows(hc, tmp_path)
    second_attempt = copy.deepcopy(attempt)
    second_attempt["id"] = other_hex(attempt["id"])
    second_attempt["notice"] = intent["id"]
    mutate_field(second_attempt, "lifecycle", "wrong")
    forged_delivered = dict(unsent, action="allocate-notice-delivered", reason="forged positive outcome")
    rows.extend([second_attempt, forged_delivered])
    write_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()
    hc.members["dev-sol2"]["status"] = "idle"

    assert_allocate_holds_same_and_cross(hc, tmp_path, before, 0)


def test_q2263_truly_unrelated_transport_history_does_not_block_exact_retry(hc, tmp_path):
    rows, _intent, attempt, _unsent = first_refused_rows(hc, tmp_path)
    foreign_attempt = copy.deepcopy(attempt)
    foreign_attempt["id"] = other_hex(attempt["id"])
    mutate_field(foreign_attempt, "lifecycle", "wrong")
    mutate_field(foreign_attempt, "notice", "wrong")
    foreign_receipt = receipt_for_attempt(foreign_attempt, receipt_id="c" * 32)
    rows.extend([foreign_attempt, foreign_receipt])
    write_events(tmp_path, rows)
    hc.members["dev-sol2"]["status"] = "idle"

    assert allocate_cli() == 0
    assert len(hc.transport) == 1
    assert hc.keys == []
    assert actions(tmp_path).count("allocate-notice-delivered") == 1


def test_q2263_legacy_no_attempt_unsent_without_notice_remains_retryable(hc, tmp_path):
    hc.members["dev-sol2"]["status"] = "working"
    assert allocate_cli() == 1
    rows = events(tmp_path)
    unsent = next(row for row in rows if row["action"] == "allocate-notice-unsent")
    unsent.pop("notice", None)
    write_events(tmp_path, rows)
    hc.members["dev-sol2"]["status"] = "idle"

    assert allocate_cli() == 0
    assert len(hc.transport) == 1
    assert hc.keys == []
    assert actions(tmp_path).count("allocate-notice-delivered") == 1


def test_q2263_reversed_allocation_intent_no_proof_holds_same_and_cross(hc, tmp_path):
    hc.members["dev-sol2"]["status"] = "working"
    assert allocate_cli() == 1
    rows = events(tmp_path)
    allocation_index = next(index for index, row in enumerate(rows) if row["action"] == "allocate")
    intent_index = next(index for index, row in enumerate(rows) if row["action"] == "allocate-notice-intent")
    rows[allocation_index], rows[intent_index] = rows[intent_index], rows[allocation_index]
    write_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()
    hc.members["dev-sol2"]["status"] = "idle"

    assert_allocate_holds_same_and_cross(hc, tmp_path, before, 0)


@pytest.mark.parametrize("conflicting", [False, True])
def test_q2263_duplicate_or_conflicting_allocation_no_proof_holds(hc, tmp_path, conflicting):
    hc.members["dev-sol2"]["status"] = "working"
    assert allocate_cli() == 1
    rows = events(tmp_path)
    allocation_index = next(index for index, row in enumerate(rows) if row["action"] == "allocate")
    duplicate = copy.deepcopy(rows[allocation_index])
    if conflicting:
        duplicate["at"] = duplicate["at"] + "-conflict"
    rows.insert(allocation_index + 1, duplicate)
    write_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()
    hc.members["dev-sol2"]["status"] = "idle"

    assert_allocate_holds_same_and_cross(hc, tmp_path, before, 0)


def apply_q2263_seeded_mutation(rows: list[dict], mutation: str) -> list[dict]:
    rows = copy.deepcopy(rows)
    intent = next(row for row in rows if row["action"] == "allocate-notice-intent")
    unsent = next(row for row in rows if row["action"] == "allocate-notice-unsent")
    attempts = [row for row in rows if row["action"] == "allocate-transport-attempt"]
    if mutation == "duplicate-intent":
        rows.insert(2, dict(intent, id=other_hex(intent["id"])))
    elif mutation == "duplicate-allocation":
        allocation_index = next(index for index, row in enumerate(rows) if row["action"] == "allocate")
        rows.insert(allocation_index + 1, copy.deepcopy(rows[allocation_index]))
    elif mutation == "reverse-allocation-intent":
        allocation_index = next(index for index, row in enumerate(rows) if row["action"] == "allocate")
        intent_index = next(index for index, row in enumerate(rows) if row["action"] == "allocate-notice-intent")
        rows[allocation_index], rows[intent_index] = rows[intent_index], rows[allocation_index]
    elif mutation == "latest-unsent-absent-notice":
        extra = copy.deepcopy(unsent)
        extra.pop("notice", None)
        rows.append(extra)
    elif mutation == "latest-unsent-null-notice":
        rows.append(dict(unsent, notice=None))
    elif mutation == "intervening-unsent-null":
        unsent["notice"] = None
        rows.append(copy.deepcopy(unsent | {"notice": intent["id"]}))
    elif mutation == "wrong-notice-attempt":
        extra = copy.deepcopy(attempts[-1])
        extra["id"] = other_hex(extra["id"])
        mutate_field(extra, "notice", "wrong")
        rows.append(extra)
    elif mutation == "wrong-lifecycle-attempt":
        extra = copy.deepcopy(attempts[-1])
        extra["id"] = other_hex(extra["id"])
        mutate_field(extra, "lifecycle", "wrong")
        rows.append(extra)
    elif mutation == "wrong-lifecycle-receipt":
        receipt = receipt_for_attempt(attempts[-1], receipt_id="d" * 32)
        mutate_field(receipt, "lifecycle", "wrong")
        rows.append(receipt)
    elif mutation == "move-unsent-after-second-attempt":
        rows = [row for row in rows if row["action"] != "allocate-notice-unsent"]
        rows.append(unsent)
    else:
        raise AssertionError(f"unknown mutation {mutation}")
    return rows


@pytest.mark.parametrize(("field", "value"), [
    ("target", "sol1"),
    ("text", "ALLOCATE opencode pod1"),
    ("by", "dev-astra"),
    ("by_role", "astra"),
    ("by_terminal", "t999"),
    ("by_session", "session-replaced"),
    ("by_created_ms", 9999),
    ("by_pid", 9999),
])
def test_q2263_intent_allocation_identity_mismatch_holds_before_notifier(hc, tmp_path, field, value):
    hc.members["dev-sol2"]["status"] = "working"
    assert allocate_cli() == 1
    rows = events(tmp_path)
    intent = next(row for row in rows if row["action"] == "allocate-notice-intent")
    intent[field] = value
    write_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()
    hc.members["dev-sol2"]["status"] = "idle"

    assert_allocate_holds_same_and_cross(hc, tmp_path, before, 0)


@pytest.mark.parametrize("mode", ["absent", "null", "wrong"])
def test_q2263_explicit_proof_rejects_related_transport_lifecycle_mismatch(hc, tmp_path, mode):
    intent, receipt = production_uncertain_receipt(hc, tmp_path)
    rows = events(tmp_path)
    attempt = next(row for row in rows if row["action"] == "allocate-transport-attempt"
                   and row["id"] == receipt["attempt"])
    extra = copy.deepcopy(attempt)
    extra["id"] = other_hex(attempt["id"])
    extra["notice"] = intent["id"]
    mutate_field(extra, "lifecycle", mode)
    rows.append(extra)
    write_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()

    assert allocate_cli_proof(intent["id"]) == 1
    assert events_path(tmp_path).read_bytes() == before
    assert len(hc.transport) == 1
    assert hc.keys == []
    assert "allocate-notice-delivered" not in actions(tmp_path)


def test_q2263_reversed_attempt_receipt_chronology_not_hidden_by_delivered(hc, tmp_path):
    intent, receipt = production_uncertain_receipt(hc, tmp_path)
    rows = events(tmp_path)
    attempt_index = next(index for index, row in enumerate(rows)
                         if row["action"] == "allocate-transport-attempt")
    receipt_index = next(index for index, row in enumerate(rows)
                         if row["action"] == "allocate-transport-receipt")
    rows[attempt_index], rows[receipt_index] = rows[receipt_index], rows[attempt_index]
    rows.append({
        "at": "synthetic", "action": "allocate-notice-delivered",
        "lifecycle": intent["lifecycle"], "notice": intent["id"], "reason": "forged positive outcome",
    })
    write_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()

    assert_allocate_holds_same_and_cross(hc, tmp_path, before, 1)
    assert receipt["action"] == "allocate-transport-receipt"


def test_q2263_unsent_after_receipt_chronology_not_hidden_by_delivered(hc, tmp_path):
    intent, _receipt = production_uncertain_receipt(hc, tmp_path)
    rows = events(tmp_path)
    unsent = {
        "at": "synthetic", "action": "allocate-notice-unsent",
        "lifecycle": intent["lifecycle"], "notice": intent["id"], "reason": "contradictory no-transport outcome",
    }
    delivered = dict(unsent, action="allocate-notice-delivered", reason="forged positive outcome")
    rows.extend([unsent, delivered])
    write_events(tmp_path, rows)
    before = events_path(tmp_path).read_bytes()

    assert_allocate_holds_same_and_cross(hc, tmp_path, before, 1)


def test_q2263_seeded_contradictory_mutations_hold_without_writes_or_transport(hc, tmp_path):
    base_rows, _intent = second_attempt_crash_rows(hc, tmp_path)
    mutations = [
        "duplicate-intent", "duplicate-allocation", "reverse-allocation-intent",
        "latest-unsent-absent-notice", "latest-unsent-null-notice",
        "intervening-unsent-null", "wrong-notice-attempt", "wrong-lifecycle-attempt",
        "wrong-lifecycle-receipt", "move-unsent-after-second-attempt",
    ]
    random.Random(2263).shuffle(mutations)
    hc.members["dev-sol2"]["status"] = "idle"

    for mutation in mutations:
        rows = apply_q2263_seeded_mutation(base_rows, mutation)
        write_events(tmp_path, rows)
        before = events_path(tmp_path).read_bytes()
        assert_allocate_holds_same_and_cross(hc, tmp_path, before, 1)
