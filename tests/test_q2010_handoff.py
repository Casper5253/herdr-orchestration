"""Q-2010: handoff advisory notices must never type into an unsafe Codex composer."""

from __future__ import annotations

import copy
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from hx import handoff_check, host, say

STATUS = "  gpt-5.2-codex high · 91% context left"
EMPTY = f"› \n\n{STATUS}\n"
USER_DRAFT = f"› keep my exact draft\n\n{STATUS}\n"
POPUP = f"› \n\n{STATUS}\nApprove this action?\n"
FOREIGN_DRAFT = f'› <hc from="t81 dev-opencode">foreign note</hc>\n\n{STATUS}\n'
STAGED_BUSY = (
    '› <hc from="t80 dev-sol2">Idle hand-off 39eb3ab4f4104c9fb7a4b8c8328ae190 (cloud finish) '
    'from dev-cloud1 to dev-sol1 still has no observed new turn after 60 seconds. '
    'Inspect the existing hand-off. The original report was not resent.</hc>'
    f'\n\n{STATUS}\n'
    'tab to queue message\n'
)


class Incomplete(str):
    complete = False
    how = "ocr"


def member(name: str, address: str, *, status: str = "idle", kind: str = "codex") -> host.Member:
    team, role = host._split_name(name)
    return host.Member(
        name=name, team=team, role=role, kind=kind, status=status, cwd="/repo",
        address=address, session_id=f"ses-{name}", session_reason="synthetic",
        focused=None, turn=4, created_ms=17, pid=123,
    )


class AdvisoryHc(host.HcHost):
    def __init__(self) -> None:
        super().__init__("t80")
        self.members = {
            "dev-sol2": member("dev-sol2", "t80"),
            "dev-sol1": member("dev-sol1", "t7z"),
            "dev-astra": member("dev-astra", "t7y"),
        }
        self.views = {"dev-astra": EMPTY}
        self.transport: list[tuple[str, str]] = []
        self.checked: list[dict] = []
        self.keys: list[tuple[str, ...]] = []
        self.mode = "success"
        self.lock = threading.Lock()
        self.result = host.SendResult(started=True, status="working", turn=4, ended=False, reason=None)

    def own(self):
        return copy.deepcopy(self.members["dev-sol2"])

    def info(self, name: str):
        return copy.deepcopy(self.members[name])

    def team(self, prefix: str):
        return {row["name"]: copy.deepcopy(row) for row in self.members.values() if row["name"].startswith(prefix)}

    def read(self, name: str, lines: int = 60):
        view = self.views[name]
        if self.mode == "identity-turn-change":
            self.members[name]["turn"] += 1
            self.mode = "raced"
        elif self.mode == "identity-created-change":
            self.members[name]["created_ms"] += 1
            self.mode = "raced"
        elif self.mode == "identity-address-change":
            self.members[name]["address"] = "t99"
            self.mode = "raced"
        elif self.mode == "identity-session-change":
            self.members[name]["session_id"] = "ses-replaced"
            self.mode = "raced"
        return view

    def send_checked(self, name: str, text: str, **kwargs):
        with self.lock:
            self.checked.append({key: value for key, value in kwargs.items() if key != "expected_member"})
            wanted = kwargs.get("if_status")
            current = self.members[name]
            if self.mode == "race-in-send":
                current["status"] = "working"
                self.mode = "raced"
            if wanted is not None and current["status"] != wanted:
                return host.SendResult(started=False, status=current["status"], turn=None,
                                       ended=False, reason="status_mismatch")
            self.transport.append((name, text))
            if self.mode == "ambiguous-staged":
                self.views[name] = f'› <hc from="t80 dev-sol2">{text}</hc>\n\n{STATUS}\n'
                return host.SendResult(started=None, status="idle", turn=None, ended=False, reason=None)
            current["turn"] += 1
            current["status"] = "working"
            return self.result

    def press(self, member, *keys: str) -> bool:
        self.keys.append(tuple(keys))
        return True


@pytest.fixture
def hc(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AdvisoryHc:
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_LEDGER_PATH", str(tmp_path / ".hx" / "ledger.json"))
    monkeypatch.setenv("HX_LEASES_PATH", str(tmp_path / "leases.json"))
    monkeypatch.setenv("HX_LEASES_LOCK_PATH", str(tmp_path / "leases.lock"))
    monkeypatch.setenv("HX_LOCK_PATH", str(tmp_path / ".hx" / "ledger.lock"))
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    return AdvisoryHc()


def run_observer(hc: AdvisoryHc, tmp_path: Path) -> None:
    path = tmp_path / "report.json"
    path.write_text(json.dumps({"id": "report", "state": "accepted"}), encoding="utf-8")
    check = {
        "recipient": "dev-sol1", "sender": "dev-sol2", "source": "local report",
        "sent_at": 100.0, "flag_to": "astra", "address": "t7z", "created_ms": 17, "turn": 4,
    }
    now = 100.0

    def sleep(seconds: float) -> None:
        nonlocal now
        now += seconds

    handoff_check.run(path, check, detected=hc, ready=lambda: None,
                      clock=lambda: now, sleep=sleep)


def observe_once(hc: AdvisoryHc, tmp_path: Path) -> dict:
    run_observer(hc, tmp_path)
    return json.loads((tmp_path / "handoff-checks" / "report.json").read_text(encoding="utf-8"))


def test_a_preexisting_working_empty_codex_gets_no_advisory_transport(hc, tmp_path):
    hc.members["dev-astra"]["status"] = "working"
    receipt = observe_once(hc, tmp_path)
    assert receipt["notification"] == "pending"
    assert "working" in receipt["notification_reason"]
    assert hc.transport == []
    assert hc.keys == []
    assert hc.views["dev-astra"] == EMPTY


@pytest.mark.parametrize("case", ["submit", "edited", "replaced", "incomplete", "lost"])
def test_q2245_t8m_cloud_finish_claims_one_enter_for_its_exact_alert(hc, tmp_path, case, monkeypatch):
    from hx import say_receipts

    monkeypatch.setattr(say_receipts, "SUBMIT_POLL_SECONDS", 0)
    hc.members["dev-sol2"]["address"] = "t8r"
    hc.members["dev-astra"]["address"] = "t8m"
    hc.members["dev-cloud2"] = member("dev-cloud2", "t92", kind="devin")
    path = tmp_path / "3ecf9b43559e49a7b41a19950ce9cf96.json"
    observation = tmp_path / "handoff-checks" / path.name
    check = dict(child="dev-cloud2", child_address="t92", child_created_ms=17, child_turn=3,
                 recipient="dev-sol2", sender="dev-cloud2", source="cloud finish", flag_to="astra",
                 sent_at=100, parent_at_dispatch=hc.own())
    # The entire visible composer from stuck-t8m-1231.txt.
    captured = (
        '› <hc from="t8r dev-sol2">Idle hand-off 3ecf9b43559e49a7b41a19950ce9cf96 (cloud finish) from dev-\n'
        '  cloud2 to dev-sol2 still has no observed new turn after 60 seconds. Inspect the existing hand-off.\n'
        '  The original report was not resent.</hc>\n\n\n'
        '  GPT-6.3-Astra medium · ~\\Documents\\Projects\\herdr-orchestration · Read Astra design brief\n'
        '                                                                           ⚠ 2 warnings · f2 to view\n'
    )
    now = 100

    def sleep(seconds):
        nonlocal now
        now += seconds

    def send(name, text, **kwargs):
        assert name == "dev-astra" and kwargs["if_status"] == "idle"
        hc.transport.append((name, text))
        return host.SendResult(started=False, status="idle", turn=4, ended=False, reason=None)

    def read(name, lines):
        if not hc.transport or hc.keys:
            return EMPTY
        if json.loads(observation.read_text()).get("notification_enter_attempted"):
            if case == "edited":
                return USER_DRAFT
            if case == "incomplete":
                return Incomplete(captured)
            if case == "replaced":
                hc.members[name]["pid"] += 1
        return captured

    def press(target, *keys):
        assert json.loads(observation.read_text())["notification_enter_attempted"] is True
        hc.keys.append(keys)
        if case == "lost":
            return False
        hc.members["dev-astra"]["turn"] += 1
        return True

    hc.send_checked, hc.read, hc.press = send, read, press
    for _ in range(2):
        handoff_check.run(path, check, detected=hc, ready=lambda: None, clock=lambda: now, sleep=sleep)
    receipt = json.loads(observation.read_text())
    assert len(hc.transport) == 1
    assert receipt.get("notification_enter_attempted") is True
    assert hc.keys == ([("enter",)] if case in {"submit", "lost"} else [])
    assert receipt["notification"] == ("delivered" if case == "submit" else "uncertain")


def test_a_preexisting_working_user_draft_is_preserved_byte_for_byte(hc, tmp_path):
    hc.members["dev-astra"]["status"] = "working"
    hc.views["dev-astra"] = USER_DRAFT
    receipt = observe_once(hc, tmp_path)
    assert receipt["notification"] == "pending"
    assert hc.transport == []
    assert hc.keys == []
    assert hc.views["dev-astra"] == USER_DRAFT


def test_the_saved_working_astra_envelope_and_tab_prompt_are_preserved(hc, tmp_path):
    hc.members["dev-astra"]["status"] = "working"
    hc.views["dev-astra"] = STAGED_BUSY
    receipt = observe_once(hc, tmp_path)
    assert receipt["notification"] == "pending"
    assert hc.transport == []
    assert hc.keys == []
    assert hc.views["dev-astra"] == STAGED_BUSY


def test_an_idle_user_draft_is_never_overwritten_or_submitted(hc, tmp_path):
    hc.views["dev-astra"] = USER_DRAFT
    receipt = observe_once(hc, tmp_path)
    assert receipt["notification"] == "pending"
    assert "composer" in receipt["notification_reason"]
    assert hc.transport == []
    assert hc.keys == []
    assert hc.views["dev-astra"] == USER_DRAFT


def test_idle_to_working_before_transport_is_a_proven_conditional_no_send(hc, tmp_path):
    hc.mode = "race-in-send"
    receipt = observe_once(hc, tmp_path)
    assert receipt["notification"] == "pending"
    assert hc.transport == []
    assert hc.keys == []
    assert hc.checked == [{"if_status": "idle"}]


def test_ambiguous_possibly_staged_transport_gets_no_enter_or_replay(hc, tmp_path):
    hc.mode = "ambiguous-staged"
    receipt = observe_once(hc, tmp_path)
    before = hc.views["dev-astra"]
    assert receipt["notification"] == "uncertain"
    assert len(hc.transport) == 1
    assert hc.keys == []
    assert hc.views["dev-astra"] == before

    again = observe_once(hc, tmp_path)
    assert again["notification"] == "uncertain"
    assert len(hc.transport) == 1
    assert hc.keys == []


def test_positive_automatic_transport_is_delivered_without_enter(hc, tmp_path):
    receipt = observe_once(hc, tmp_path)
    assert receipt["notification"] == "delivered"
    assert len(hc.transport) == 1
    assert hc.checked == [{"if_status": "idle"}]
    assert hc.keys == []
    assert receipt["observed_at"] == 160


def test_a_foreign_sender_draft_is_never_overwritten_or_submitted(hc, tmp_path):
    hc.views["dev-astra"] = FOREIGN_DRAFT
    receipt = observe_once(hc, tmp_path)
    assert receipt["notification"] == "pending"
    assert hc.transport == []
    assert hc.keys == []
    assert hc.views["dev-astra"] == FOREIGN_DRAFT


def test_an_incomplete_composer_read_defers_without_transport(hc, tmp_path):
    hc.views["dev-astra"] = Incomplete(EMPTY)
    receipt = observe_once(hc, tmp_path)
    assert receipt["notification"] == "pending"
    assert hc.transport == []
    assert hc.keys == []


def test_started_without_receiver_turn_evidence_is_uncertain_not_delivered(hc, tmp_path):
    hc.result = host.SendResult(started=True, status="working", turn=None, ended=False, reason=None)
    receipt = observe_once(hc, tmp_path)
    assert receipt["notification"] == "uncertain"
    assert len(hc.transport) == 1
    assert hc.keys == []


def test_popup_below_the_footer_defers_without_transport(hc, tmp_path):
    hc.views["dev-astra"] = POPUP
    receipt = observe_once(hc, tmp_path)
    assert receipt["notification"] == "pending"
    assert hc.transport == []
    assert hc.keys == []


def test_unknown_receiver_session_defers_without_transport(hc, tmp_path):
    hc.members["dev-astra"]["session_id"] = None
    receipt = observe_once(hc, tmp_path)
    assert receipt["notification"] == "pending"
    assert hc.transport == []
    assert hc.keys == []


@pytest.mark.parametrize("mode", [
    "identity-turn-change", "identity-created-change", "identity-address-change", "identity-session-change",
])
def test_receiver_identity_change_after_the_composer_read_defers_without_transport(hc, tmp_path, mode):
    hc.mode = mode
    receipt = observe_once(hc, tmp_path)
    assert receipt["notification"] == "pending"
    assert hc.transport == []
    assert hc.keys == []


def test_busy_deferral_parks_deterministically_and_normal_later_say_is_unblocked(hc, tmp_path, monkeypatch):
    astra = hc.members["dev-astra"]
    astra["status"] = "working"
    first = observe_once(hc, tmp_path)
    assert first["notification"] == "pending"
    assert hc.transport == []

    astra["status"] = "idle"
    hc.views["dev-astra"] = EMPTY
    monkeypatch.setattr(host, "detect", lambda: hc)
    assert say.say("astra", "[team report from dev-sol2] ordinary later report") == 0
    assert [text for _name, text in hc.transport] == ["[team report from dev-sol2] ordinary later report"]
    assert len(hc.transport) == 1
    assert hc.keys == []


def test_concurrent_observers_have_at_most_one_conditional_transport_attempt(hc, tmp_path):
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _index: run_observer(hc, tmp_path), range(2)))

    receipt = json.loads((tmp_path / "handoff-checks" / "report.json").read_text(encoding="utf-8"))
    assert receipt["notification"] == "delivered"
    assert len(hc.transport) == 1
    assert len(hc.checked) == 1
    assert hc.keys == []


def test_integer_turn_receipt_with_staged_notice_is_not_delivery(hc, tmp_path):
    original_send = hc.send_checked

    def staged_send(name, text, **kwargs):
        original_send(name, text, **kwargs)
        hc.members[name]["turn"] = 4
        hc.views[name] = f'\u203a <hc from="t80 dev-sol2">{text}</hc>\n\n{STATUS}\n'
        return host.SendResult(started=True, status="idle", turn=4, ended=False, reason=None)

    hc.send_checked = staged_send
    receipt = observe_once(hc, tmp_path)
    assert receipt["notification"] == "uncertain"
    assert len(hc.transport) == 1 and hc.keys == []
    assert observe_once(hc, tmp_path)["notification"] == "uncertain"
    assert len(hc.transport) == 1


def test_advisory_does_not_send_without_delivery_admission(hc, tmp_path, monkeypatch):
    monkeypatch.setattr(say, "_admit_delivery", lambda *args, **kwargs: (False, "admission unavailable: synthetic"))
    receipt = observe_once(hc, tmp_path)
    assert receipt["notification"] == "pending"
    assert hc.transport == [] and hc.keys == []


def test_bound_recipient_turn_changed_before_preflight_is_held(hc, tmp_path, monkeypatch):
    original_admission = say._admit_delivery

    def raced_admission(*args, **kwargs):
        result = original_admission(*args, **kwargs)
        hc.members["dev-astra"]["turn"] += 1
        return result

    monkeypatch.setattr(say, "_admit_delivery", raced_admission)
    receipt = observe_once(hc, tmp_path)
    assert receipt["notification"] == "pending"
    assert hc.transport == [] and hc.keys == []


@pytest.mark.parametrize("view", [
    host.ReadText(EMPTY, complete=False, why="truncated", how="screen"),
])
def test_advisory_holds_incomplete_draft(hc, tmp_path, view):
    hc.views["dev-astra"] = view
    receipt = observe_once(hc, tmp_path)
    assert receipt["notification"] == "pending"
    assert hc.transport == [] and hc.keys == []
    assert hc.views["dev-astra"] == view


def test_legacy_pid_binding_without_terminal_generation_cannot_send(hc, tmp_path):
    receiver = hc.members["dev-astra"]
    receiver.update(created_ms=None, session_reason="v1 binding accepted by pid")
    original_read = hc.read

    def replaced_read(name, lines=60):
        screen = original_read(name, lines)
        receiver["pid"] = 456
        return screen

    hc.read = replaced_read
    receipt = observe_once(hc, tmp_path)
    assert receipt["notification"] == "pending"
    assert hc.transport == [] and hc.keys == []


@pytest.mark.parametrize("field, value", [("created_ms", None), ("pid", None)])
def test_advisory_requires_complete_terminal_generation_and_pid(hc, tmp_path, field, value):
    hc.members["dev-astra"][field] = value
    receipt = observe_once(hc, tmp_path)
    assert receipt["notification"] == "pending"
    assert hc.transport == [] and hc.keys == []


def test_receiver_pid_changes_after_composer_read_are_held(hc, tmp_path):
    original_read = hc.read

    def changed_read(name, lines=60):
        screen = original_read(name, lines)
        hc.members[name]["pid"] = 456
        return screen

    hc.read = changed_read
    assert observe_once(hc, tmp_path)["notification"] == "pending"
    assert hc.transport == [] and hc.keys == []


def test_receiver_pid_change_after_transport_is_uncertain_without_replay(hc, tmp_path):
    original_read = hc.read

    def changed_confirmation(name, lines=60):
        screen = original_read(name, lines)
        if hc.transport:
            hc.members[name]["pid"] = 456
        return screen

    hc.read = changed_confirmation
    receipt = observe_once(hc, tmp_path)
    assert receipt["notification"] == "uncertain"
    assert len(hc.transport) == 1 and hc.keys == []
    assert observe_once(hc, tmp_path)["notification"] == "uncertain"
    assert len(hc.transport) == 1
