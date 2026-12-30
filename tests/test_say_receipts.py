from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from hx import briefs, devin, host, ledger, say, say_intent, say_outbox, say_receipts, say_replay, say_routing


_Q572 = Path(__file__).parent / "fixtures" / "q572"
_Q869_CODEX_BUSY = Path(__file__).parent / "fixtures" / "q869-codex-busy.json"
_Q878_OPENCODE_QUEUED = Path(__file__).parent / "fixtures" / "q878-opencode-queued.txt"
_Q904_OPENCODE_BUSY_BEFORE = Path(__file__).parent / "fixtures" / "q904-opencode-busy-before.txt"
_Q904_OPENCODE_BUSY_AFTER = Path(__file__).parent / "fixtures" / "q904-opencode-busy-after.txt"


@pytest.mark.parametrize("sidebar", [False, True])
def test_captured_opencode_home_allows_delivery(fake, capsys, sidebar):
    screen = (_Q572 / "opencode-home.txt").read_text(encoding="utf-8")
    if sidebar:
        rows = screen.splitlines()
        width = max(len(row) for row in rows)
        screen = "\n".join(row.ljust(width + 2) + "│ Todo: finish report" for row in rows)
    fake.views["dev-opencode"] = screen
    assert say.say("opencode", "brief ends here") == 0
    assert capsys.readouterr().out.endswith("submitted\n")
    assert len(fake.sent) == 1


@pytest.mark.parametrize("example", ["Fix broken tests", "What is the tech stack of this project?"])
def test_opencode_rotating_placeholder_is_an_empty_composer(example):
    """20 Nov: OpenCode 1.19.5 rotates the example inside its placeholder."""
    assert host._composer_empty(f'Ask anything… "{example}"', "opencode")
    assert not host._composer_empty("Fix broken tests", "opencode")


@pytest.mark.parametrize("filename,kind,expected", [
    ("q1858-opencode-idle.txt", "opencode", "idle"),
    ("q1858-opencode-busy.txt", "opencode", "busy"),
    ("q1858-devin-idle.txt", "devin", "idle"),
    ("q1858-devin-busy.txt", "devin", "busy"),
])
def test_q1858_recorded_screen_pane_states(filename, kind, expected):
    screen = (Path(__file__).parent / "fixtures" / filename).read_text(encoding="utf-8")
    assert host.pane_state(screen, kind) == expected


def test_devin_guide_placeholder_can_be_idle():
    screen = (Path(__file__).parent / "fixtures" / "q1858-devin-idle.txt").read_text(encoding="utf-8")
    screen = screen.replace(
        "Ask Devin to build features, fix bugs, or work on your code",
        "Guide Devin while it works")
    assert host.pane_state(screen, "devin") == "idle"


def test_opencode_sidebar_does_not_hide_an_existing_draft(fake, capsys):
    screen = (_Q572 / "opencode-home.txt").read_text(encoding="utf-8")
    screen = screen.replace('Ask anything… "What is the tech stack of this project?"', "my existing draft")
    rows = screen.splitlines()
    width = max(len(row) for row in rows)
    fake.views["dev-opencode"] = "\n".join(
        row.ljust(width + 2) + "│ Todo: finish report" for row in rows)
    assert say.say("opencode", "brief ends here") == 1
    assert "pending (composer not empty)" in capsys.readouterr().out
    assert fake.sent == []
    assert fake.keys == []


def test_a_different_codex_draft_gets_no_key_for_our_message(fake, capsys):
    """Q-2448: this draft ends in our words but is a longer message of someone else."""
    fake.members["dev-lead"].update(kind="codex", status="working")
    fake.advance = False
    other = (_Q572 / "codex-wrapped.txt").read_text(encoding="utf-8")
    other = other.rsplit("\n", 2)[0] + "\n  tab to queue message\n"
    views = iter([_CODEX_IDLE_EMPTY, _CODEX_IDLE_EMPTY, other])
    fake.read = lambda *args: host.ReadText(next(views, other), complete=True, how="screen")
    fake.press = lambda member, *keys: fake.keys.append(list(keys)) or True
    assert say.say("lead", "brief ends here") == 1
    assert "something other than this message" in capsys.readouterr().out
    assert fake.keys == []


def test_delayed_wrapped_codex_paste_is_not_receipted_before_tab(fake, capsys):
    fake.members["dev-lead"].update(kind="codex", status="working")
    fake.advance = False
    wrapped = _CODEX_BUSY_STAGED.replace("[team from dev-codex] brief", "[team from dev-codex]\n  brief")
    views = iter([_CODEX_IDLE_EMPTY, _CODEX_IDLE_EMPTY, wrapped, _CODEX_BUSY_QUEUED])
    fake.read = lambda *args: host.ReadText(next(views), complete=True, how="screen")
    fake.press = lambda member, *keys: fake.keys.append(list(keys)) or True
    assert say.say("lead", "brief ends here") == 0
    assert capsys.readouterr().out.endswith("queued\n")
    assert fake.keys == [["tab"]]


def test_empty_codex_without_turn_advance_is_uncertain(fake, capsys):
    fake.members["dev-lead"].update(kind="codex", status="working")
    fake.advance = False
    assert say.say("lead", "brief ends here") == 1
    assert "uncertain (empty composer without submission evidence)" in capsys.readouterr().out
    assert fake.keys == []


@pytest.mark.parametrize("scenario", json.loads(_Q869_CODEX_BUSY.read_text(encoding="utf-8")),
                         ids=lambda scenario: scenario["case"])
def test_codex_busy_receipt_uses_live_send_evidence(fake, capsys, scenario):
    member = fake.members["dev-lead"]
    member.update(kind="codex", status=scenario["status_before"],
                  turn=scenario["turn_before"], session_id="01a2011f")
    fake.advance = False

    def send_checked(name, text, **_):
        fake.sent.append((name, text))
        member.update(status=scenario["status_after"], turn=scenario["turn_after"])
        return host.SendResult(started=scenario["started"], status=scenario["status_before"],
                               turn=scenario["sent_turn"], ended=False, reason=None)

    fake.send_checked = send_checked
    fake.views["dev-lead"] = _CODEX_IDLE_EMPTY
    assert say.say("lead", "brief ends here") == int(scenario["expected"] == "uncertain")
    receipt = capsys.readouterr().out.rpartition(": ")[2].split(maxsplit=1)[0]
    assert receipt == scenario["expected"]
    assert fake.keys == (
        [["keys", "t24", "enter"]] if scenario["case"].startswith("dropped") else [])


def test_uncertain_receipt_records_submission_evidence(fake, capsys):
    fake.members["dev-lead"].update(kind="codex", session_id="session-after-compact")
    fake.advance = False
    fake.press = lambda member, *keys: False
    assert say.say("lead", "brief ends here") == 1
    capsys.readouterr()
    records = say.records_for("dev__codex")
    record = next(record for _, record, _ in records if record and record.get("body") == "brief ends here")
    evidence = record["receipt_evidence"]
    assert evidence["sent_turn"] == 4
    assert evidence["session_id"] == "session-after-compact"
    assert evidence["samples"]
    assert evidence["samples"][0]["turn"] == 4
    assert evidence["samples"][0]["status"] == "idle"
    assert evidence["samples"][0]["session_id"] == "session-after-compact"
    assert evidence["samples"][0]["composer"] == "empty"
    assert isinstance(evidence["samples"][0]["at_ms"], int)


def _member(name, role=None, kind="codex", status="idle", address="t1"):
    team, parsed = host._split_name(name, policy={
        "team_prefix": "dev-", "seat_name_compound_roles": ["sol-orch", "astra-deep"]})
    return host.Member(
        name=name, team=team, role=role or parsed,
        kind=kind, status=status, cwd="C:\\repo", address=address,
        session_id=None, session_reason=None, focused=None, turn=4)


# Live screen shapes, captured read-only with `hc read` on 16 Nov. A mid-turn
_CODEX_STATUS = "  gpt-5.2-codex high · 91% context left"
_CODEX_BUSY_STAGED = (
    "• Working (13m 15s • esc to interrupt)\n\n"
    '› <hc from="t9">[team from dev-codex] brief ends here</hc>\n\n'
    f"{_CODEX_STATUS}\n  tab to queue message\n")
_CODEX_FOREIGN_PREFIX = f"› [team\n\n{_CODEX_STATUS}\n"
_CODEX_WRAPPED_FOREIGN_TAIL = (
    '› <hc from="t9">[team from dev-codex] brief ends here</hc>\n'
    "  plus the creator's own addition\n\n"
    f"{_CODEX_STATUS}\n")
_CODEX_BLANK_PROMPT_STAGED = (
    "› \n"
    '  <hc from="t9">[team from dev-codex] brief ends here</hc>\n\n'
    f"{_CODEX_STATUS}\n")
_CODEX_IDLE_STAGED_QUOTED = (
    "Earlier output quoting tab to queue message while explaining keys\n\n"
    '› <hc from="t9">[team from dev-codex] brief ends here</hc>\n\n'
    f"{_CODEX_STATUS}\n")
_CODEX_STAGED_WITH_EDIT = (
    '› <hc from="t9">[team from dev-codex] brief ends here</hc> more\n\n'
    f"{_CODEX_STATUS}\n")
_DEVIN_STAGED_WRAP = (
    '❭ <hc from="t9">[team from dev-codex] brief ends\n'
    "  here</hc>\n" + "─" * 20 + "\nSWE-2 High · accept edits")
_OPENCODE_STAGED_WRAP = (
    '┃ <hc from="t9">[team from dev-codex] brief\n'
    "┃ ends here</hc>\n"
    "┃ \n"
    "Build · opencode")
_CODEX_BUSY_QUEUED = (
    "• Working (13m 15s • esc to interrupt)\n\n"
    "• Queued follow-up inputs\n"
    '  ↳ <hc from="t9">[team from dev-codex] brief ends here</hc>\n'
    "    shift+← edit last queued message\n\n"
    f"› Ask Codex to do anything\n\n{_CODEX_STATUS}\n")
_CODEX_IDLE_STAGED = (
    '› <hc from="t9">[team from dev-codex] brief ends here</hc>\n\n'
    f"{_CODEX_STATUS}\n")
_CODEX_IDLE_EMPTY = f"› \n\n{_CODEX_STATUS}\n"
_CODEX_FOREIGN_DRAFT = f"› remind me to buy milk\n\n{_CODEX_STATUS}\n"
_DEVIN_EMPTY = "❭ Guide Devin while it works\n" + "─" * 20 + "\nSWE-2 High · accept edits"
_OPENCODE_EMPTY = "┃  \nBuild · opencode"

# The 1 Dec Q-1311 brief that receipted uncertain. OpenCode 1.19.5 replaces a
_Q1321_BODY = ("New brief: read C:/Users/caspe/Documents/Projects/"
               "herdr-orchestration-q1306/.hx/briefs/Q-1311.md and do "
               "exactly that. Work in that worktree.")
_Q1321_TEXT = f"[team from dev-codex] {_Q1321_BODY}"
_OPENCODE_PASTE_CHIP = ("┃\n"
                        "┃  [Pasted ~1 lines]\n"
                        "┃\n"
                        "┃  Build · DeepSeek V4.1 Flash 1017 OpenCode Go\n"
                        "╹▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀")
_OPENCODE_CHIP_TRANSCRIPT = (
    "  █▀▀█ █▀▀█ █▀▀█ █▀▀▄ █▀▀▀ █▀▀█ █▀▀█ █▀▀█\n"
    "\n"
    "  ▌ Running the next check\n"
    "\n"
    "  [team from dev-codex] New brief: read C:/Users/caspe/Documents/\n"
    "  Projects/herdr-orchestration-q1306/.hx/briefs/Q-1311.md and do\n"
    "  exactly that. Work in that worktree.\n"
    "\n")
_OPENCODE_CHIP_IDLE = "  ▌ Running the next check\n\n"
_OPENCODE_CHIP_WORKING = (_OPENCODE_CHIP_IDLE + _OPENCODE_PASTE_CHIP
                          + "\n  •⬝⬝⬝⬝⬝⬝  esc interrupt")


class FakeHc:

    def __init__(self):
        self.members = {
            "dev-codex": _member("dev-codex", address="t9"),
            "dev-lead": _member("dev-lead", role="lead", kind="claude", address="t24"),
            "dev-opencode": _member("dev-opencode", kind="opencode", address="t13"),
            "dev-devin": _member("dev-devin", kind="devin", address="t46"),
        }
        self.sent = []
        self.keys = []
        self.views = {}
        self.attempt_error = None
        self.on_send = None
        self.advance = True

    def own(self):
        return self.members["dev-codex"]

    def all_members(self):
        return list(self.members.values())

    def team(self, prefix):
        return {m["name"]: m for m in self.members.values() if m["name"].startswith(prefix)}

    def info(self, name):
        return self.members[name]

    def send(self, name, text):
        return 0

    def send_checked(self, name, text, **_):
        if self.attempt_error:
            raise self.attempt_error
        self.sent.append((name, text))
        status = self.members[name]["status"]
        if self.advance:
            self.members[name]["turn"] += 1
        if self.on_send:
            self.on_send(name)
        return host.SendResult(started=True, status=status, turn=4, ended=False, reason=None)

    def send_slash(self, member, command):
        return True

    def read(self, name, lines=200):
        empty = {"codex": _CODEX_IDLE_EMPTY, "devin": _DEVIN_EMPTY,
                 "opencode": _OPENCODE_EMPTY}
        text = self.views.get(name, empty.get(self.members[name]["kind"], "some output\n>"))
        if isinstance(text, host.ReadText):
            return text
        return host.ReadText(text, complete=True, how="screen")

    def press(self, member, *keys):
        self.keys.append(["keys", member["address"], *keys])
        member["turn"] += 1
        self.views["dev-lead"] = "submitted\n>"
        return True


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path):
    monkeypatch.setattr(say_receipts, "SUBMIT_POLL_SECONDS", 0.005)
    monkeypatch.setattr(say_receipts, "KEY_SETTLE_SECONDS", 0.001)
    monkeypatch.setattr(say_intent, "RESUBMIT_WAIT_SECONDS", 0.005)
    monkeypatch.setattr(say_receipts, "POLL_INTERVAL_SECONDS", 0.001)
    # The resubmit wait is read from policy.json, whose 15s value overrides the
    monkeypatch.setattr(say_intent, "_resubmit_wait_seconds", lambda policy: 0.005)
    hc = FakeHc()
    monkeypatch.setenv("HC_TERMINAL_ID", "t9")
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(host, "detect", lambda: hc)
    monkeypatch.setattr(say, "_under_pressure", lambda name: False)
    return hc


def test_a_submitted_send_prints_one_receipt_line(fake, capsys):
    fake.on_send = lambda name: fake.members["dev-lead"].update(status="working")
    assert say.say("lead", "status please") == 0
    (line,) = capsys.readouterr().out.splitlines()
    assert line.endswith(" -> t24: submitted")
    assert fake.keys == []


def test_say_records_task_ref_from_a_brief_pointer(fake, capsys, tmp_path):
    brief = tmp_path / ".hx" / "briefs" / "Q-379.md"
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text(
        "Jotarium: Q-379\n"
        "\nOutside check: focused tests pass.\n"
        "\nInvariants: existing tests pass.\n"
        "\nBlast radius: hx/say.py.\n",
        encoding="utf-8",
    )
    fake.members["dev-opencode"]["cwd"] = str(tmp_path)
    assert say.say("opencode", f"Read {brief}", force=True) == 0
    records = list((tmp_path / ".hx" / "outbox").rglob("*.json"))
    record = next(
        json.loads(path.read_text(encoding="utf-8"))
        for path in records
        if "Q-379.md" in json.loads(path.read_text(encoding="utf-8")).get("body", "")
    )
    assert record["task_id"] == "Q-379"
    assert record["target"] == "dev-opencode"


def _arm_brief(tmp_path: Path, arm: str | None = None) -> Path:
    brief = tmp_path / ".hx" / "briefs" / "q1709-arm.md"
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text(
        "Jotarium: Q-1709\n"
        "Outside check: focused tests pass.\n"
        f"Project: {tmp_path}\n"
        "Invariants: existing armless briefs pass.\n"
        "Blast radius: hx/say.py.\n"
        + (arm + "\n" if arm else ""),
        encoding="utf-8",
    )
    return brief


def _send_as_lead(fake, target: str, brief: Path) -> int:
    fake.own = lambda: fake.members["dev-lead"]
    return say.say(target, f"New brief: read {brief} and do exactly that.")


def test_q1709_arm_replay_to_the_wrong_worker_is_refused_before_sending(fake, capsys, tmp_path):
    brief = _arm_brief(tmp_path, "Arm: sol-orch")

    with pytest.raises(briefs.BriefError) as exc:
        _send_as_lead(fake, "codex", brief)

    message = str(exc.value)
    assert "expected worker sol-orch" in message
    assert "actual receiver codex" in message
    assert "send this brief to sol-orch" in message
    assert fake.sent == []


def test_the_same_arm_brief_passes_to_the_named_worker(fake, capsys, tmp_path):
    brief = _arm_brief(tmp_path, "Arm: sol-orch")
    fake.members["dev-sol-orch"] = _member("dev-sol-orch", kind="codex", address="t55")

    assert _send_as_lead(fake, "sol-orch", brief) == 0

    assert fake.sent and fake.sent[0][0] == "dev-sol-orch"


def test_force_does_not_bypass_arm_validation(fake, capsys, tmp_path):
    brief = _arm_brief(tmp_path, "Arm: sol-orch")
    fake.own = lambda: fake.members["dev-lead"]

    with pytest.raises(briefs.BriefError):
        say.say("codex", f"New brief: read {brief} and do exactly that.", force=True)

    assert fake.sent == []


def test_a_brief_without_an_arm_line_is_unaffected(fake, capsys, tmp_path):
    brief = _arm_brief(tmp_path)
    fake.members["dev-opencode"]["cwd"] = str(tmp_path)

    assert _send_as_lead(fake, "opencode", brief) == 0

    assert fake.sent and fake.sent[0][0] == "dev-opencode"


def test_an_observed_model_mismatch_is_refused_with_the_fix(fake, capsys, tmp_path, monkeypatch):
    brief = _arm_brief(tmp_path, "Arm: sol-orch gpt-6.3-astra")
    fake.members["dev-sol-orch"] = _member("dev-sol-orch", kind="codex", address="t55")
    fake.members["dev-sol-orch"]["session_id"] = "sid-astra"
    monkeypatch.setattr(
        say.context,
        "_codex_applied_model",
        lambda sid, sessions_dir=None: {"model": "gpt-6.2-sol", "source": "test rollout"}
        if sid == "sid-astra" else None,
    )

    with pytest.raises(briefs.BriefError) as exc:
        _send_as_lead(fake, "sol-orch", brief)

    message = str(exc.value)
    assert "expected model gpt-6.3-astra" in message
    assert "actual model gpt-6.2-sol" in message
    assert "change the Arm line" in message
    assert fake.sent == []


def test_a_codex_footer_model_mismatch_is_refused(fake, capsys, tmp_path):
    brief = _arm_brief(tmp_path, "Arm: sol-orch gpt-6.3-astra")
    fake.members["dev-sol-orch"] = _member("dev-sol-orch", kind="codex", address="t55")

    with pytest.raises(briefs.BriefError) as exc:
        _send_as_lead(fake, "sol-orch", brief)

    message = str(exc.value)
    assert "expected model gpt-6.3-astra" in message
    assert "actual model gpt-5.2-codex" in message
    assert fake.sent == []


def test_an_unobservable_model_is_not_checked_and_does_not_block_a_matching_worker(fake, capsys, tmp_path):
    brief = _arm_brief(tmp_path, "Arm: sol-orch gpt-6.3-astra")
    fake.members["dev-sol-orch"] = _member("dev-sol-orch", kind="codex", address="t55")
    fake.views["dev-sol-orch"] = "output\n› \n  91% context left\n"

    assert _send_as_lead(fake, "sol-orch", brief) == 0

    captured = capsys.readouterr()
    assert "model was not checked" in captured.err
    assert fake.sent and fake.sent[0][0] == "dev-sol-orch"


def test_a_busy_receiver_is_reported_queued(fake, capsys):
    fake.members["dev-lead"]["status"] = "working"
    assert say.say("lead", "queued note") == 0
    assert capsys.readouterr().out.splitlines()[-1].endswith(" -> t24: queued")


def test_no_visible_paste_means_no_enter_press(fake, capsys):
    fake.advance = False
    fake.views["dev-lead"] = "completely different screen\n>"
    assert say.say("lead", "hi") == 1
    assert " -> t24: uncertain" in capsys.readouterr().out
    assert fake.keys == []


def test_a_turn_advance_proves_submission(fake, capsys):
    fake.views["dev-lead"] = "completely different screen\n>"
    assert say.say("lead", "hi") == 0
    assert capsys.readouterr().out.endswith("submitted\n")
    assert fake.keys == []


def test_same_turn_working_status_is_not_submission(fake, capsys):
    fake.advance = False
    fake.members["dev-lead"]["status"] = "idle"
    fake.on_send = lambda name: fake.members["dev-lead"].update(status="working")
    assert say.say("lead", "hi") == 1
    assert " -> t24: uncertain" in capsys.readouterr().out


def test_a_working_send_with_no_advance_is_uncertain_not_queued(fake, capsys):
    fake.members["dev-lead"]["status"] = "working"
    fake.advance = False
    assert say.say("lead", "hi") == 1
    assert " -> t24: uncertain" in capsys.readouterr().out


def test_busy_opencode_send_marked_queued_gets_queued_receipt(fake, capsys):
    fake.members["dev-lead"].update(kind="opencode", status="working")
    fake.advance = False
    fake.views["dev-lead"] = _OPENCODE_EMPTY

    def show_queued(name):
        queued = _Q878_OPENCODE_QUEUED.read_text(encoding="utf-8")
        fake.views[name] = queued.replace("queued note", fake.sent[-1][1])
    fake.on_send = show_queued

    assert say.say("lead", "queued note") == 0
    assert capsys.readouterr().out.splitlines()[-1].endswith(" -> t24: queued")
    assert fake.keys == []
    assert not host._queue_holds(fake.views["dev-lead"], "opencode", "another message")
    assert not host._queue_holds("QUEUED\n\nqueued note", "opencode", "queued note")


def test_send_not_attempted_is_pending_and_retried(fake, capsys):
    fake.attempt_error = host.SendNotAttempted("hc not found")
    assert say.say("lead", "retry me") == 1
    assert " -> t24: pending" in capsys.readouterr().out
    fake.attempt_error = None
    fake.on_send = lambda name: fake.members["dev-lead"].update(status="working")
    assert say.retry_pending() == 0
    assert any(call[1].endswith("retry me") for call in fake.sent)


def test_a_dead_role_record_resolves_once_with_a_reason(fake, capsys, tmp_path):
    fake.members.pop("dev-lead")
    path = say._write_outbox("dev__codex", "dev-codex", "dev-lead",
                           "old report", "[team from dev-codex] old report")
    assert say.retry_pending() == 1
    out = capsys.readouterr().out
    assert " -> dev-lead: failed" in out and "undeliverable" in out
    assert json.loads(path.read_text())["state"] == "failed"
    capsys.readouterr()
    assert say.retry_pending() == 0
    assert "No pending messages for dev-codex." in capsys.readouterr().out




@pytest.mark.parametrize("draft", [
    _CODEX_FOREIGN_DRAFT, _CODEX_FOREIGN_PREFIX,
    _CODEX_WRAPPED_FOREIGN_TAIL, _CODEX_BLANK_PROMPT_STAGED,
    _CODEX_IDLE_STAGED.replace('from="t9"', 'from="other"'),
    _CODEX_IDLE_STAGED.replace("brief ends here", "briefendshere"),
])
def test_existing_draft_is_pending_without_typing(fake, capsys, tmp_path, draft):
    fake.members["dev-lead"]["kind"] = "codex"
    fake.views["dev-lead"] = draft
    assert say.say("lead", "brief ends here") == 1
    assert "pending (composer not empty)" in capsys.readouterr().out
    assert fake.sent == []
    assert fake.keys == []
    record = next((tmp_path / ".hx" / "outbox").rglob("*.json"))
    assert json.loads(record.read_text())["state"] == "pending"
    fake.views["dev-lead"] = _CODEX_IDLE_EMPTY
    assert say.retry_pending() == 0
    assert len(fake.sent) == 1


@pytest.mark.parametrize("kind,empty", [
    ("codex", _CODEX_IDLE_EMPTY),
    ("codex", _CODEX_BUSY_QUEUED),
    ("devin", _DEVIN_EMPTY),
    ("devin", _DEVIN_EMPTY.replace("Guide Devin while it works",
        "Ask Devin to build features, fix bugs, or work on your code")),
    ("opencode", _OPENCODE_EMPTY),
])
def test_empty_composers_and_placeholders_allow_delivery(fake, capsys, kind, empty):
    fake.members["dev-lead"]["kind"] = kind
    fake.views["dev-lead"] = empty
    assert say.say("lead", "brief ends here") == 0
    assert capsys.readouterr().out.endswith("submitted\n")
    assert len(fake.sent) == 1
    assert fake.keys == []


@pytest.mark.parametrize("kind,staged,empty,key,word", [
    ("codex", _CODEX_BUSY_STAGED, _CODEX_BUSY_QUEUED, "tab", "queued"),
    ("codex", _CODEX_IDLE_STAGED, _CODEX_IDLE_EMPTY, "enter", "submitted"),
    ("codex", _CODEX_IDLE_STAGED_QUOTED, _CODEX_IDLE_EMPTY, "enter", "submitted"),
    ("codex", _CODEX_BLANK_PROMPT_STAGED, _CODEX_IDLE_EMPTY, "enter", "submitted"),
    ("devin", _DEVIN_STAGED_WRAP, _DEVIN_EMPTY, "enter", "submitted"),
    ("opencode", _OPENCODE_STAGED_WRAP, _OPENCODE_EMPTY, "enter", "submitted"),
])
def test_newly_staged_paste_gets_provider_key(fake, capsys, monkeypatch, kind, staged, empty, key, word):
    monkeypatch.setattr(devin, "pane_denied_line", lambda name: "")
    fake.members["dev-lead"]["kind"] = kind
    fake.views["dev-lead"] = empty
    fake.on_send = lambda name: fake.views.update({name: staged})
    def press(member, *keys):
        fake.keys.append(list(keys))
        fake.views["dev-lead"] = empty
        return True
    fake.press = press
    assert say.say("lead", "brief ends here") == 0
    assert capsys.readouterr().out.endswith(word + "\n")
    assert fake.keys == [[key]]


@pytest.mark.parametrize("kind,staged,empty,working", [
    ("opencode", _OPENCODE_STAGED_WRAP, _OPENCODE_EMPTY,
     _OPENCODE_EMPTY + "\n╹▀▀▀▀▀\n  •⬝⬝⬝⬝⬝⬝  esc interrupt"),
    ("devin", _DEVIN_STAGED_WRAP, _DEVIN_EMPTY,
     "⠐⠒ Thinking · 1s\n" + "─" * 20 + "\n" + _DEVIN_EMPTY),
], ids=["opencode", "devin"])
@pytest.mark.parametrize("case,expected", [
    ("status", "submitted"),
    ("screen", "submitted"),
    ("dropped", "lost-unstarted"),
    ("unrelated_work", "uncertain"),
    ("already_working", "uncertain"),
    ("already_spinning", "uncertain"),
    ("quoted_spinner", "lost-unstarted"),
    ("queued", "queued"),
    ("foreign_draft", "uncertain"),
])
def test_same_turn_worker_receipts(fake, capsys, tmp_path, monkeypatch,
                                   kind, staged, empty, working, case, expected):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(devin, "pane_denied_line", lambda name: "")
    member = fake.members["dev-lead"]
    busy_before = case in {"queued", "already_working"}
    member.update(kind=kind, status="working" if busy_before else "idle")
    fake.views["dev-lead"] = working if busy_before or case == "already_spinning" else empty
    fake.advance = False

    def send(name):
        if case in {"status", "unrelated_work"}:
            member["status"] = "working"
        elif case == "screen":
            fake.views[name] = working
        elif case == "queued":
            fake.views[name] = staged
        elif case == "foreign_draft":
            fake.views[name] = staged.replace("ends", "edited")
        elif case == "quoted_spinner":
            fake.views[name] = f"Earlier output: esc interrupt and Thinking\n\n{empty}"

    def press(member, *keys):
        fake.keys.append(list(keys))
        fake.views["dev-lead"] = working
        return True

    fake.on_send = send
    fake.press = press
    if case == "unrelated_work":
        send_checked = fake.send_checked
        fake.send_checked = lambda *args: {**send_checked(*args), "started": False}
    code = say.say("lead", "brief ends here")
    receipt = capsys.readouterr().out.partition(" -> t24: ")[2]
    assert receipt.split()[0] == expected, receipt
    assert code == int(expected in ("uncertain", "lost-unstarted"))
    assert fake.keys == ([["enter"]] if case in {"queued", "dropped", "quoted_spinner"} else [])


@pytest.mark.parametrize("after", [_CODEX_IDLE_STAGED, _CODEX_STAGED_WITH_EDIT,
    _CODEX_IDLE_STAGED.replace("brief ends here", "EDITED brief ends here")])
def test_still_nonempty_after_key_is_pending(fake, capsys, after):
    fake.members["dev-lead"]["kind"] = "codex"
    fake.views["dev-lead"] = _CODEX_IDLE_EMPTY
    fake.on_send = lambda name: fake.views.update({name: _CODEX_IDLE_STAGED})
    def press(member, *keys):
        fake.keys.append(list(keys))
        fake.views["dev-lead"] = after
        return True
    fake.press = press
    assert say.say("lead", "brief ends here") == 1
    assert "pending (paste still staged after enter)" in capsys.readouterr().out
    assert fake.keys == [["enter"]]


def test_unidentified_composer_does_not_type(fake, capsys):
    fake.members["dev-lead"]["kind"] = "codex"
    fake.views["dev-lead"] = "no composer visible"
    assert say.say("lead", "hi") == 1
    assert "uncertain (no composer identified)" in capsys.readouterr().out
    assert fake.sent == []
    assert fake.keys == []


_DEVIN_COMPOSER = Path(__file__).parent / "fixtures" / "devin-composer"
_DEVIN_IDLE_234 = (_DEVIN_COMPOSER / "idle-v3000.11.234.txt").read_text(encoding="utf-8")
_DEVIN_QUEUED_234 = (_DEVIN_COMPOSER / "queued-v3000.11.234.txt").read_text(encoding="utf-8")
_DEVIN_FULL_234 = (_DEVIN_COMPOSER / "full-v3000.11.234.txt").read_text(encoding="utf-8")
_DEVIN_QUEUED_TEXT = "[team from dev-lead] New brief: read .hx/briefs/q632-e2e-repair.md and do exactly that."


@pytest.mark.parametrize("edited", [False, True])
def test_devin_full_composer_retries_only_the_sent_text(fake, capsys, monkeypatch, edited):
    from hx.__main__ import main

    fake.members["dev-lead"]["kind"] = "devin"
    fake.views["dev-lead"] = _DEVIN_IDLE_234
    fake.advance = False
    body = ("Please use the synthetic worktree to review the requested fix, run the "
            "existing local checks, and report the exact outcome with the path to the "
            "saved evidence. Keep this fixture local.")
    denied = ("Denied for you (a denied call cancels your turn): sample-deploy, "
              "sample-push, sample-upload, sample-publish, sample-admin, "
              "sample-install, sample-release, sample-reset, sample-remove")
    monkeypatch.setattr(devin, "pane_denied_line", lambda name: denied)
    staged = _DEVIN_FULL_234.replace("sample-remove", "edited") if edited else _DEVIN_FULL_234
    fake.on_send = lambda name: fake.views.update({name: staged})

    def press(member, *keys):
        fake.keys.append(list(keys))
        fake.views["dev-lead"] = _DEVIN_IDLE_234
        return True

    fake.press = press
    assert main(["say", "lead", body]) == int(edited)
    assert fake.sent == [("dev-lead", f"[team from dev-codex] {body} {denied}")]
    if edited:
        assert fake.keys == []
        assert "uncertain (staged Devin text differs from send)" in capsys.readouterr().out
    else:
        assert fake.keys == [["enter"]]
        assert capsys.readouterr().out.endswith("submitted\n")


def test_cli_pending_retry_keeps_send_away_from_compacting_devin(fake, capsys):
    from hx.__main__ import main

    fake.members["dev-lead"].update(kind="devin", session_id="ses-devin")
    fake.views["dev-lead"] = _DEVIN_IDLE_234.replace(
        "Ask Devin to build features, fix bugs, or work on your code", "existing draft")
    assert main(["say", "lead", "brief ends here"]) == 1
    assert "pending (composer not empty)" in capsys.readouterr().out
    fake.views["dev-lead"] = _DEVIN_IDLE_234
    led = ledger.default_ledger()
    led.mutate_leases(lambda leases: leases["sessions"].update({
        "ses-devin": {"agent": "dev-lead", "session_id": "ses-devin",
                      "token": "fixture", "state": "compacting"},
    }))

    assert main(["say", "--pending"]) == 1
    assert "pending (compaction compacting)" in capsys.readouterr().out
    assert fake.sent == []
    assert fake.keys == []

    led.mutate_leases(lambda leases: leases["sessions"].pop("ses-devin"))
    assert main(["say", "--pending"]) == 0
    assert len(fake.sent) == 1


@pytest.mark.parametrize("fixture", [_DEVIN_IDLE_234, _DEVIN_QUEUED_234])
def test_devin_v3000_composer_is_identified_and_empty(fixture):
    """Q-616: Devin v3000.11.234 keeps `❭` above the footer rule; the
    placeholder means nothing is staged."""
    staged = host._composer_text(fixture, "devin")
    assert staged == "Ask Devin to build features, fix bugs, or work on your code"
    assert host._composer_empty(staged, "devin")
    assert host._submit_key(fixture, "devin") == ("enter", "submitted")


def test_devin_queue_holds_only_the_sent_text():
    """The `── 1 queued ──` banner's `○` rows hold sends waiting for Enter."""
    assert host._queue_holds(_DEVIN_QUEUED_234, "devin", _DEVIN_QUEUED_TEXT)
    assert not host._queue_holds(_DEVIN_QUEUED_234, "devin", "a different message")
    assert not host._queue_holds(_DEVIN_IDLE_234, "devin", _DEVIN_QUEUED_TEXT)


@pytest.mark.parametrize("fixture", [_DEVIN_IDLE_234, _DEVIN_QUEUED_234])
def test_incomplete_devin_history_read_is_not_composer_evidence(fake, capsys, fixture):
    """An incomplete Devin read is unknown even when its visible tail looks empty."""
    fake.members["dev-lead"]["kind"] = "devin"
    fake.views["dev-lead"] = host.ReadText(
        fixture, complete=False, why="printed", how="history")
    assert say.say("lead", "brief ends here") == 1
    assert "composer read incomplete" in capsys.readouterr().out
    assert fake.sent == []
    assert fake.keys == []


def test_devin_queued_send_is_flushed_by_one_enter(fake, capsys):
    """Q-616, second shape: the send lands in Devin's `1 queued` list and the
    composer shows the placeholder. One Enter on the empty input sends it."""
    fake.members["dev-lead"]["kind"] = "devin"
    fake.views["dev-lead"] = _DEVIN_IDLE_234
    fake.advance = False

    def queue_our_send(name):
        fake.views["dev-lead"] = _DEVIN_QUEUED_234.replace(
            "[team from dev-lead] New brief: read .hx/briefs/q632-e2e-\n"
            "  repair.md and do exactly that.",
            fake.sent[-1][1])
    fake.on_send = queue_our_send

    def flush(member, *keys):
        fake.keys.append(list(keys))
        fake.views["dev-lead"] = _DEVIN_IDLE_234
        return True
    fake.press = flush
    assert say.say("lead", "brief ends here") == 0
    assert capsys.readouterr().out.endswith("submitted\n")
    assert fake.keys == [["enter"]]
    assert len(fake.sent) == 1




def _opencode_ack(tmp_path: Path, address: str, text: str, received_ms: int) -> None:
    directory = tmp_path / "state" / "hc-bindings"
    directory.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256("".join(text.split()).encode("utf-8")).hexdigest()
    (directory / f"{address}.json").write_text(json.dumps({
        "v": 2, "terminal": address, "provider": "opencode",
        "chat_ack": {"text_sha256": digest, "received_ms": received_ms},
    }), encoding="utf-8")


def _busy_opencode_sidebar() -> str:
    screen = (Path(__file__).parent / "fixtures" / "q1858-opencode-busy.txt").read_text(encoding="utf-8")
    rows = screen.splitlines()
    width = max(len(row) for row in rows)
    return "\n".join(row.ljust(width + 2) + "│ Todo: finish report" for row in rows)


def test_busy_opencode_pane_ack_proves_submission(fake, capsys, tmp_path, monkeypatch):
    """Q-862: a busy OpenCode pane keeps its turn, so the fresh message ack in
    its binding file is the submission evidence — no key press needed."""
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    fake.members["dev-lead"].update(kind="opencode", status="working")
    fake.advance = False
    fake.views["dev-lead"] = _busy_opencode_sidebar()
    _opencode_ack(tmp_path, "t24", "[team from dev-codex] brief ends here",
                  int(time.time() * 1000) + 60_000)
    assert say.say("lead", "brief ends here") == 0
    assert capsys.readouterr().out.endswith("submitted\n")
    assert fake.keys == []


@pytest.mark.parametrize("case", ["missing", "stale", "different"])
def test_opencode_ack_gaps_stay_uncertain(fake, capsys, tmp_path, monkeypatch, case):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    fake.members["dev-lead"].update(kind="opencode", status="working")
    fake.advance = False
    fake.views["dev-lead"] = _busy_opencode_sidebar()
    if case == "stale":
        _opencode_ack(tmp_path, "t24", "[team from dev-codex] brief ends here",
                      int(time.time() * 1000) - 60_000)
    elif case == "different":
        _opencode_ack(tmp_path, "t24", "a different recent message",
                      int(time.time() * 1000) + 60_000)
    assert say.say("lead", "brief ends here") == 1
    assert "uncertain (empty composer without submission evidence)" in capsys.readouterr().out
    assert fake.keys == []


def test_busy_opencode_midturn_transcript_message_is_submitted(fake, capsys):
    """Q-904, 22 Nov 20:55 (send 127ea686): a busy OpenCode folds the message
    into its running turn. Turn and status stay put, the composer stays empty,
    and the text appears in the transcript with no QUEUED label — that
    transcript row is the submission evidence."""
    fake.members["dev-lead"].update(kind="opencode", status="working")
    fake.advance = False
    before = _Q904_OPENCODE_BUSY_BEFORE.read_text(encoding="utf-8")
    after = _Q904_OPENCODE_BUSY_AFTER.read_text(encoding="utf-8")
    fake.views["dev-lead"] = before
    fake.on_send = lambda name: fake.views.update({name: after})
    assert say.say("lead", "brief ends here") == 0
    assert capsys.readouterr().out.endswith("submitted\n")
    assert fake.keys == []


def test_busy_opencode_unchanged_transcript_stays_uncertain(fake, capsys):
    fake.members["dev-lead"].update(kind="opencode", status="working")
    fake.advance = False
    fake.views["dev-lead"] = _Q904_OPENCODE_BUSY_BEFORE.read_text(encoding="utf-8")
    assert say.say("lead", "brief ends here") == 1
    assert "uncertain (empty composer without submission evidence)" in capsys.readouterr().out
    assert fake.keys == []


def test_opencode_paste_summary_chip_going_busy_is_not_delivery(fake, capsys):
    """Q-1321, 1 Dec: a >150-char brief is pasted, so OpenCode shows a
    `[Pasted ~N lines]` chip instead of the words. Busy can be unrelated work;
    without a fresh transcript row or ack the staged chip is not a receipt."""
    fake.members["dev-lead"].update(kind="opencode", status="idle")
    fake.views["dev-lead"] = _OPENCODE_EMPTY
    fake.advance = False

    def send(name):
        fake.members[name]["status"] = "working"
        fake.views[name] = _OPENCODE_CHIP_WORKING
    fake.on_send = send
    assert say.say("lead", _Q1321_BODY) == 1
    assert capsys.readouterr().out.endswith(
        "pending (paste still staged; busy is not submission evidence)\n")
    assert fake.keys == []
    assert fake.sent == [("dev-lead", _Q1321_TEXT)]


def test_opencode_paste_summary_chip_with_new_transcript_row_is_submitted(fake, capsys):
    fake.members["dev-lead"].update(kind="opencode", status="idle")
    fake.views["dev-lead"] = _OPENCODE_EMPTY
    fake.advance = False
    fake.on_send = lambda name: fake.views.update(
        {name: _OPENCODE_CHIP_TRANSCRIPT + _OPENCODE_PASTE_CHIP})
    assert say.say("lead", _Q1321_BODY) == 0
    assert capsys.readouterr().out.endswith("submitted\n")
    assert fake.keys == []


def test_unsubmitted_opencode_paste_summary_chip_is_not_submitted(fake, capsys):
    fake.members["dev-lead"].update(kind="opencode", status="idle")
    fake.views["dev-lead"] = _OPENCODE_EMPTY
    fake.advance = False
    fake.on_send = lambda name: fake.views.update(
        {name: _OPENCODE_CHIP_IDLE + _OPENCODE_PASTE_CHIP})
    assert say.say("lead", _Q1321_BODY) == 1
    assert " -> t24: pending" in capsys.readouterr().out
    assert fake.keys == []


def test_devin_foreign_queue_never_earns_enter(fake, capsys):
    fake.members["dev-lead"]["kind"] = "devin"
    fake.views["dev-lead"] = _DEVIN_QUEUED_234
    fake.advance = False
    assert say.say("lead", "brief ends here") == 1
    assert "uncertain" in capsys.readouterr().out
    assert fake.keys == []


def test_devin_send_still_queued_after_enter_is_pending(fake, capsys):
    fake.members["dev-lead"]["kind"] = "devin"
    fake.views["dev-lead"] = _DEVIN_IDLE_234
    fake.advance = False

    def queue_our_send(name):
        fake.views["dev-lead"] = _DEVIN_QUEUED_234.replace(
            "[team from dev-lead] New brief: read .hx/briefs/q632-e2e-\n"
            "  repair.md and do exactly that.",
            fake.sent[-1][1])
    fake.on_send = queue_our_send
    fake.press = lambda member, *keys: fake.keys.append(list(keys)) or True
    assert say.say("lead", "brief ends here") == 1
    assert "pending (send still queued after enter)" in capsys.readouterr().out
    assert fake.keys == [["enter"]]


@pytest.mark.parametrize("phase", ["before", "after", "recheck"])
def test_incomplete_composer_evidence_never_earns_success(fake, capsys, phase):
    fake.members["dev-lead"]["kind"] = "codex"
    fake.advance = False
    incomplete = host.ReadText(_CODEX_IDLE_EMPTY, complete=False)
    fake.views["dev-lead"] = incomplete if phase == "before" else _CODEX_IDLE_EMPTY
    fake.on_send = lambda name: fake.views.update({name:
        incomplete if phase == "after" else _CODEX_IDLE_STAGED})
    def press(member, *keys):
        fake.keys.append(list(keys))
        fake.views["dev-lead"] = incomplete
        return True
    fake.press = press
    assert say.say("lead", "brief ends here") == 1
    assert "uncertain" in capsys.readouterr().out
    assert len(fake.sent) == (0 if phase == "before" else 1)
    assert fake.keys == ([["enter"]] if phase == "recheck" else [])


def test_incomplete_live_screen_read_of_a_working_codex_is_not_composer_evidence(fake, capsys):
    """A working Codex read without positive completeness never authorizes transport."""
    fake.members["dev-lead"]["kind"] = "codex"
    fake.views["dev-lead"] = host.ReadText(
        _CODEX_IDLE_EMPTY, complete=False, why="working", how="screen")
    fake.on_send = lambda name: fake.views.update({name: host.ReadText(
        _CODEX_IDLE_EMPTY, complete=False, why="working", how="screen")})
    assert say.say("lead", "brief ends here") == 1
    assert "composer read incomplete" in capsys.readouterr().out
    assert fake.sent == []
    assert fake.keys == []


def test_failed_submit_key_keeps_message_pending(fake, capsys):
    fake.members["dev-lead"]["kind"] = "codex"
    fake.views["dev-lead"] = _CODEX_IDLE_EMPTY
    fake.on_send = lambda name: fake.views.update({name: _CODEX_IDLE_STAGED})
    fake.press = lambda member, *keys: False
    assert say.say("lead", "brief ends here") == 1
    assert "pending (paste staged; enter press failed)" in capsys.readouterr().out


def test_cli_pending_retry_keeps_foreign_draft_untouched(fake, capsys):
    from hx.__main__ import main
    fake.members["dev-lead"]["kind"] = "codex"
    fake.views["dev-lead"] = _CODEX_FOREIGN_DRAFT
    assert main(["say", "lead", "brief ends here"]) == 1
    assert "pending (composer not empty)" in capsys.readouterr().out
    assert main(["say", "--pending"]) == 1
    assert fake.sent == []
    assert fake.keys == []
    fake.views["dev-lead"] = _CODEX_IDLE_EMPTY
    assert main(["say", "--pending"]) == 0
    assert capsys.readouterr().out.endswith("submitted\n")
    assert len(fake.sent) == 1




def _uncertain(*_args, **_kwargs):
    return "uncertain", "empty composer without submission evidence"


def _record_for(tmp_path: Path, body: str = "brief ends here") -> dict:
    for path in (tmp_path / ".hx" / "outbox").rglob("*.json"):
        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get("body") == body:
            return record
    raise AssertionError("record missing")


def test_uncertain_send_that_starts_late_gets_no_key(fake, capsys, monkeypatch, tmp_path):
    member = fake.members["dev-lead"]
    member["kind"] = "codex"
    fake.views["dev-lead"] = _CODEX_IDLE_EMPTY
    fake.advance = False
    late = {"after_send": False, "advanced": False}

    def send_checked(name, text, **_):
        fake.sent.append((name, text))
        late["after_send"] = True
        return host.SendResult(started=True, status="idle", turn=4, ended=False, reason=None)

    def info(name):
        if late["after_send"] and not late["advanced"]:
            late["advanced"] = True
            member["turn"] += 1
        return member

    fake.send_checked = send_checked
    fake.info = info
    monkeypatch.setattr(say_receipts, "_submission_evidence", _uncertain)
    assert say.say("lead", "brief ends here") == 0
    out = capsys.readouterr()
    assert out.out.endswith("submitted\n")
    assert fake.keys == []
    record = _record_for(tmp_path)
    assert record["state"] == "delivered"
    assert record["receipt_evidence"]["resume"] == {"started": "turn", "keys": 0}


def test_uncertain_send_is_resubmitted_once(fake, capsys, monkeypatch, tmp_path):
    fake.members["dev-lead"]["kind"] = "codex"
    fake.views["dev-lead"] = _CODEX_IDLE_EMPTY
    fake.advance = False
    monkeypatch.setattr(say_receipts, "_submission_evidence", _uncertain)
    assert say.say("lead", "brief ends here") == 0
    assert capsys.readouterr().out.endswith("submitted\n")
    assert fake.keys == [["keys", "t24", "enter"]]
    record = _record_for(tmp_path)
    assert record["state"] == "delivered"
    assert record["note"] == "resubmitted once"
    assert record["receipt"] == "submitted"
    assert record["receipt_evidence"]["resume"]["keys"] == 1


def test_uncertain_send_that_never_starts_is_lost_after_one_key(
        fake, capsys, monkeypatch, tmp_path):
    fake.members["dev-lead"]["kind"] = "codex"
    fake.views["dev-lead"] = _CODEX_IDLE_EMPTY
    fake.advance = False
    fake.press = lambda member, *keys: fake.keys.append(["keys", member["address"], *keys]) or True
    monkeypatch.setattr(say_receipts, "_submission_evidence", _uncertain)
    assert say.say("lead", "brief ends here") == 1
    out = capsys.readouterr()
    assert out.out.endswith("lost-unstarted\n")
    assert "hc read t24" in out.err
    assert fake.keys == [["keys", "t24", "enter"]]
    record = _record_for(tmp_path)
    assert record["state"] == "uncertain"
    assert record["note"] == "lost-unstarted"
    assert record["receipt"] == "lost-unstarted"
    capsys.readouterr()
    assert say.retry_pending() == 1
    assert fake.keys == [["keys", "t24", "enter"]]


def test_uncertain_send_with_text_still_in_the_composer_gets_no_key(fake, capsys, monkeypatch):
    fake.members["dev-lead"]["kind"] = "codex"
    fake.views["dev-lead"] = _CODEX_IDLE_EMPTY
    fake.advance = False
    fake.on_send = lambda name: fake.views.update({name: _CODEX_IDLE_STAGED})
    monkeypatch.setattr(say_receipts, "_submission_evidence", _uncertain)
    assert say.say("lead", "brief ends here") == 1
    assert " -> t24: uncertain" in capsys.readouterr().out
    assert fake.keys == []


def test_uncertain_send_to_a_working_target_gets_no_key(fake, capsys, monkeypatch):
    fake.members["dev-lead"].update(kind="codex", status="working")
    fake.advance = False
    monkeypatch.setattr(say_receipts, "_submission_evidence", _uncertain)
    assert say.say("lead", "brief ends here") == 1
    assert " -> t24: uncertain" in capsys.readouterr().out
    assert fake.keys == []


def test_resubmit_wait_seconds_come_from_policy():
    assert say._resubmit_wait_seconds({"say": {"resubmit_wait_seconds": 2.5}}) == 2.5
    assert say._resubmit_wait_seconds(
        {"say": {"resubmit_wait_seconds": -1}}) == say.RESUBMIT_WAIT_SECONDS
    assert say._resubmit_wait_seconds({}) == say.RESUBMIT_WAIT_SECONDS
def test_resubmit_wait_seconds_come_from_policy():
    assert say._resubmit_wait_seconds({"say": {"resubmit_wait_seconds": 2.5}}) == 2.5
    assert say._resubmit_wait_seconds(
        {"say": {"resubmit_wait_seconds": -1}}) == say.RESUBMIT_WAIT_SECONDS
    assert say._resubmit_wait_seconds({}) == say.RESUBMIT_WAIT_SECONDS


@pytest.mark.parametrize("role", ["opencode", "devin"])
def test_cli_pending_delivers_queued_busy_when_the_screen_is_idle(fake, capsys, tmp_path, role):
    from hx.__main__ import main

    name = f"dev-{role}"
    worker = fake.members[name]
    worker["status"] = "working"
    fake.views[name] = (Path(__file__).parent / "fixtures" / f"q1858-{role}-busy.txt").read_text(encoding="utf-8")
    assert say.say(role, "brief ends here") == 0
    assert fake.sent == []
    assert _record_for(tmp_path)["state"] == "queued-busy"

    fake.views[name] = (Path(__file__).parent / "fixtures" / f"q1858-{role}-idle.txt").read_text(encoding="utf-8")
    capsys.readouterr()
    assert main(["say", "--pending"]) == 0
    assert len(fake.sent) == 1
    assert fake.keys == []
    assert _record_for(tmp_path)["state"] == "delivered"


@pytest.mark.parametrize("role", ["opencode", "devin"])
def test_a_busy_screen_stays_queued_even_when_the_host_reports_idle(fake, capsys, tmp_path, role):
    name = f"dev-{role}"
    fake.views[name] = (Path(__file__).parent / "fixtures" / f"q1858-{role}-busy.txt").read_text(encoding="utf-8")

    assert say.say(role, "brief ends here") == 0
    assert fake.sent == []
    assert fake.keys == []
    assert _record_for(tmp_path)["state"] == "queued-busy"


def test_busy_worker_is_queued_then_delivered_on_idle(fake, capsys, tmp_path):
    worker = fake.members["dev-opencode"]
    worker["status"] = "working"

    assert say.say("opencode", "brief ends here") == 0
    assert fake.sent == []
    assert fake.keys == []
    record = _record_for(tmp_path)
    assert record["state"] == "queued-busy"
    assert record["queued_at"]
    capsys.readouterr()

    worker["status"] = "idle"
    assert say.retry_pending_for(fake, "dev-opencode")["delivered"] == 1
    assert len(fake.sent) == 1
    record = _record_for(tmp_path)
    assert record["state"] == "delivered"
    assert record["delivered_at"]

    assert say.retry_pending_for(fake, "dev-opencode")["considered"] == 0
    assert len(fake.sent) == 1


def test_idle_worker_is_delivered_at_once(fake, capsys, tmp_path):
    assert say.say("opencode", "idle message") == 0
    assert len(fake.sent) == 1
    assert fake.keys == []
    assert _record_for(tmp_path, "idle message")["state"] == "delivered"


def test_unreadable_worker_state_is_uncertain(fake, capsys, tmp_path):
    fake.members["dev-opencode"]["status"] = "unknown"

    assert say.say("opencode", "brief ends here") == 1
    assert fake.sent == []
    assert fake.keys == []
    record = _record_for(tmp_path)
    assert record["state"] == "uncertain"
    assert "unreadable" in (record["note"] or "")


def test_next_say_drains_the_older_queued_busy_message(fake, capsys, tmp_path):
    worker = fake.members["dev-opencode"]
    worker["status"] = "working"
    assert say.say("opencode", "first") == 0

    worker["status"] = "idle"
    assert say.say("opencode", "second") == 0

    assert [text for _, text in fake.sent] == [
        "[team from dev-codex] first",
        "[team from dev-codex] second",
    ]
    assert _record_for(tmp_path, "first")["state"] == "delivered"
    assert _record_for(tmp_path, "second")["state"] == "delivered"
    assert say.retry_pending_for(fake, "dev-opencode")["considered"] == 0


def test_queued_message_is_never_typed_twice(fake, capsys, tmp_path):
    worker = fake.members["dev-opencode"]
    worker["status"] = "working"
    assert say.say("opencode", "brief ends here") == 0

    counts = say.retry_pending_for(fake, "dev-opencode")
    assert counts["queued-busy"] == 1
    assert fake.sent == []

    worker["status"] = "idle"
    assert say.retry_pending_for(fake, "dev-opencode")["delivered"] == 1
    assert len(fake.sent) == 1
    assert say.retry_pending_for(fake, "dev-opencode")["considered"] == 0
    assert len(fake.sent) == 1


def test_cli_pending_delivers_a_queued_busy_message(fake, capsys, tmp_path):
    from hx.__main__ import main

    worker = fake.members["dev-opencode"]
    worker["status"] = "working"
    assert say.say("opencode", "brief ends here") == 0

    worker["status"] = "idle"
    assert main(["say", "--pending"]) == 0
    assert len(fake.sent) == 1
    assert _record_for(tmp_path)["state"] == "delivered"


def test_queued_busy_delivery_never_types_into_a_draft(fake, capsys, tmp_path):
    worker = fake.members["dev-opencode"]
    worker["status"] = "working"
    assert say.say("opencode", "brief ends here") == 0

    worker["status"] = "idle"
    fake.views["dev-opencode"] = _OPENCODE_EMPTY.replace("  ", "my existing draft", 1)
    counts = say.retry_pending_for(fake, "dev-opencode")

    assert counts["queued-busy"] == 1
    assert fake.sent == []
    assert fake.keys == []
    assert _record_for(tmp_path)["state"] == "queued-busy"


def test_forced_message_to_a_working_worker_waits(fake, capsys, tmp_path):
    fake.members["dev-opencode"]["status"] = "working"

    assert say.say("opencode", "stop now", force=True) == 0
    assert fake.sent == []
    record = _record_for(tmp_path, "stop now")
    assert record["state"] == "queued-busy"
    assert record["forced"] is True
    assert record["control"] is False


def test_queued_busy_survives_the_short_pending_age(fake, capsys, tmp_path):
    worker = fake.members["dev-opencode"]
    worker["status"] = "working"
    assert say.say("opencode", "wait for me") == 0

    path = next((tmp_path / ".hx" / "outbox").rglob("*.json"))
    record = json.loads(path.read_text(encoding="utf-8"))
    record["created_at"] = "2026-11-13T00:00:00+00:00"
    path.write_text(json.dumps(record), encoding="utf-8")

    worker["status"] = "idle"
    assert say.retry_pending_for(fake, "dev-opencode")["delivered"] == 1
    assert len(fake.sent) == 1
    assert json.loads(path.read_text(encoding="utf-8"))["state"] == "delivered"


def test_cli_pending_drains_every_idle_queued_busy_worker(fake, capsys, tmp_path):
    from hx.__main__ import main

    for name in ("dev-opencode", "dev-devin"):
        fake.members[name]["status"] = "working"
        role = name.rsplit("-", 1)[-1]
        fake.views[name] = (Path(__file__).parent / "fixtures" / f"q1858-{role}-busy.txt").read_text(encoding="utf-8")
    assert say.say("opencode", "first queue") == 0
    assert say.say("devin", "second queue") == 0
    assert fake.sent == []

    for name in ("dev-opencode", "dev-devin"):
        fake.members[name]["status"] = "idle"
        role = name.rsplit("-", 1)[-1]
        fake.views[name] = (Path(__file__).parent / "fixtures" / f"q1858-{role}-idle.txt").read_text(encoding="utf-8")
    capsys.readouterr()
    assert main(["say", "--pending"]) == 0

    assert len(fake.sent) == 2
    assert _record_for(tmp_path, "first queue")["state"] == "delivered"
    assert _record_for(tmp_path, "second queue")["state"] == "delivered"
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2
    assert all("submitted" in line for line in lines)


def test_team_watch_drains_the_real_q1914_queued_busy_replay(fake, capsys, tmp_path, monkeypatch):
    """The watcher drains an actual queued-busy outbox record on the ready edge."""
    from hx import team_watch

    fake.own = lambda: fake.members["dev-lead"]
    director = _member("dev-sol-orch", kind="codex", address="t55")
    director.update(session_id="sid-astra", created_ms=1, pid=101)
    fake.members["dev-sol-orch"] = director
    worker = fake.members["dev-opencode"]
    worker["status"] = "working"
    assert say.say("opencode", "brief ends here") == 0
    assert fake.sent == []
    assert _record_for(tmp_path)["state"] == "queued-busy"

    class KeepController:
        policy = {
            "team_prefix": "dev-",
            "seat_name_compound_roles": ["sol-orch"],
            "coordinator": {"role": "sol-orch"},
        }

        def decide(self, name):
            return {"disposition": "keep", "action": "keep"}

    steps = iter([lambda: worker.update(status="idle")])
    clock = [0.0]

    def sleep(_seconds):
        clock[0] += 1
        try:
            next(steps)()
        except StopIteration:
            pass

    notices = []
    monkeypatch.setattr(
        team_watch.say, "notify",
        lambda target, text, **_: notices.append((target, text)) or ("delivered", None))
    events = []
    rc = team_watch.watch(
        "dev", interval=1.0, timeout=30, detected=fake,
        controller=KeepController(), emit=events.append,
        sleep=sleep, clock=lambda: clock[0],
        incident_state_path=tmp_path / "team-incidents.json")

    assert rc == 0, events
    assert [name for name, _text in fake.sent] == ["dev-opencode"]
    assert [target for target, _text in notices] == ["dev-sol-orch"]
    assert _record_for(tmp_path)["state"] == "delivered"


def _cross_repo_brief(tmp_path: Path, worktree_line: str = "") -> tuple[Path, Path]:
    pane_repo = tmp_path / "herdr-orchestration"
    sg_repo = tmp_path / "sg-rain"
    brief = sg_repo / ".hx" / "briefs" / "Q-1800-perf.md"
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text(
        "Jotarium: Q-1816\n"
        "Outside check: replay passes.\n"
        f"Project: {sg_repo}\n"
        "Invariants: output byte-identical.\n"
        "Blast radius: rain/job.py, rain/calibrate.py, rain/publish.py and their tests only.\n"
        + worktree_line,
        encoding="utf-8",
    )
    pane_repo.mkdir(parents=True, exist_ok=True)
    return brief, pane_repo


def test_sg_rain_cross_repo_brief_is_refused_before_sending(fake, capsys, tmp_path):
    brief, pane_repo = _cross_repo_brief(tmp_path)
    fake.members["dev-opencode"]["cwd"] = str(pane_repo)

    with pytest.raises(briefs.BriefError) as exc:
        _send_as_lead(fake, "opencode", brief)

    message = str(exc.value)
    assert "outside receiver opencode write scope" in message
    assert "send to a pane in that repo" in message
    assert "hx ocrun --cwd" in message
    assert fake.sent == []


def test_the_same_cross_repo_brief_passes_when_the_pane_is_in_the_named_worktree(fake, capsys, tmp_path):
    brief, pane_repo = _cross_repo_brief(tmp_path)
    worktree = tmp_path / "worktrees" / "sg-rain" / "q1800"
    worktree.mkdir(parents=True)
    brief.write_text(
        brief.read_text(encoding="utf-8")
        + f"Work in the worktree {worktree}.\n",
        encoding="utf-8",
    )
    fake.members["dev-opencode"]["cwd"] = str(worktree)

    assert _send_as_lead(fake, "opencode", brief) == 0

    assert fake.sent and fake.sent[0][0] == "dev-opencode"


def test_codex_pane_may_receive_a_cross_repo_brief_inside_the_user_profile(fake, capsys, tmp_path):
    brief, pane_repo = _cross_repo_brief(tmp_path)
    fake.members["dev-codex"]["cwd"] = str(pane_repo)

    assert _send_as_lead(fake, "codex", brief) == 0

    assert fake.sent and fake.sent[0][0] == "dev-codex"


class SteeringHc(FakeHc, host.HcHost):

    def __init__(self):
        super().__init__()
        self.members["dev-worker"] = _member("dev-worker", address="t85", status="working")
        self.checked = []
        self.views["dev-worker"] = _CODEX_IDLE_EMPTY

    def send_checked(self, name, text, **kwargs):
        self.checked.append(kwargs)
        return super().send_checked(name, text, **kwargs)


@pytest.fixture
def steering_host(fake, monkeypatch):
    detected = SteeringHc()
    monkeypatch.setattr(host, "detect", lambda: detected)
    return detected


@pytest.fixture
def lead_steering(steering_host, monkeypatch):
    monkeypatch.setattr(steering_host, "own", lambda: steering_host.members["dev-lead"])
    return steering_host


def test_now_steers_same_turn_and_receipts_exact_new_input(lead_steering, capsys):
    hc = lead_steering
    hc.advance = False
    text = "[team from dev-lead] Stop and send the marker."
    hc.on_send = lambda name: hc.views.update({
        name: f'\u203a <hc from="t24">{text}</hc>\n\n{_CODEX_IDLE_EMPTY}',
    })
    assert say.say("worker", "Stop and send the marker.", now=True, control=True) == 0
    assert hc.checked == [{"if_status": "working"}]
    assert hc.keys == []
    assert capsys.readouterr().out.endswith("steered\n")


def test_now_requires_team_lead(steering_host):
    for flags in ({}, {"force": True}, {"control": True}):
        with pytest.raises(ValueError, match="unauthorized correction"):
            say.say("worker", "do this now", now=True, **flags)
    assert steering_host.sent == []


def test_steer_never_reenters_for_foreign_draft_or_old_transcript(lead_steering, capsys):
    hc = lead_steering
    hc.advance = False
    text = "[team from dev-lead] Stop and send the marker."
    hc.views["dev-worker"] = f'\u203a <hc from="t24">{text}</hc>\n\n{_CODEX_IDLE_EMPTY}'
    hc.on_send = lambda name: hc.views.update({
        name: f'\u203a <hc from="t24">{text}</hc>\n\n{_CODEX_FOREIGN_DRAFT}',
    })
    assert say.say("worker", "Stop and send the marker.", now=True, control=True) == 1
    assert "no same-turn submission evidence" in capsys.readouterr().out
    assert hc.keys == []


def test_now_drops_only_the_exact_superseded_native_tail(lead_steering, monkeypatch):
    hc = lead_steering
    hc.advance = False
    sender = hc.members["dev-lead"]
    key = say._sender_key(sender)
    stale = "[team from dev-lead] Old instruction for the probe."
    old = say._write_outbox(key, sender["name"], "dev-worker", "Old instruction for the probe.", stale)
    say._write_state(old, "delivered", receipt="queued")
    queue = "\u2022 Queued follow-up inputs\n  \u21b3 Other sender note\n"
    hint = "    shift+\u2190 edit last queued message\n\n"
    def view(draft=""):
        return f"{queue}{hint}\u203a {draft}\n\n{_CODEX_STATUS}\n"
    hc.views["dev-worker"] = f'{queue}  \u21b3 <hc from="t24">{stale}</hc>\n{hint}{_CODEX_IDLE_EMPTY}'
    def press(member, *keys):
        hc.keys.append(keys)
        hc.views[member["name"]] = view(f'<hc from="t24">{stale}</hc>' if keys == ("shift+left",) else "")
        return True
    monkeypatch.setattr(hc, "press", press)
    replacement = "[team from dev-lead] Use the corrected instruction."
    hc.on_send = lambda name: hc.views.update({
        name: f'\u203a <hc from="t24">{replacement}</hc>\n\n{view()}',
    })
    assert say.say("worker", "Use the corrected instruction.", now=True, control=True, supersedes=old.stem) == 0
    assert hc.keys == [("shift+left",), ("ctrl+u",)]
    assert say._record_state(say._read_record(old)) == "cancelled"
    assert say._codex_followups(hc.views["dev-worker"]) == ["Othersendernote"]


def test_now_cancels_explicitly_superseded_held_followup_before_sending(lead_steering, monkeypatch):
    hc = lead_steering
    hc.advance = False
    sender = hc.members["dev-lead"]
    key = say._sender_key(sender)
    old = say._write_outbox(key, sender["name"], "dev-worker", "stale", "[team from dev-lead] stale")
    say._write_state(old, "queued-busy")
    monkeypatch.setattr(say_replay, "_flush_queued_busy_for",
                        lambda *args, **kwargs: pytest.fail("urgent delivery should not drain old work first"))
    replacement = "[team from dev-lead] Correction for held follow-up."
    hc.on_send = lambda name: hc.views.update({
        name: f'\u203a <hc from="t24">{replacement}</hc>\n\n{_CODEX_IDLE_EMPTY}',
    })
    assert say.say("worker", "Correction for held follow-up.", control=True, now=True, supersedes=old.stem) == 0
    assert say._record_state(say._read_record(old)) == "cancelled"
    assert hc.sent == [("dev-worker", replacement)]


def test_now_leaves_a_non_tail_native_followup_and_other_queue_entries_alone(lead_steering):
    hc = lead_steering
    sender = hc.members["dev-lead"]
    stale = "[team from dev-lead] Old instruction for the probe."
    old = say._write_outbox(say._sender_key(sender), sender["name"], "dev-worker",
                            "Old instruction for the probe.", stale)
    say._write_state(old, "delivered", receipt="queued")
    hc.views["dev-worker"] = (
        f'\u2022 Queued follow-up inputs\n  \u21b3 <hc from="t24">{stale}</hc>\n'
        "  \u21b3 Newer unrelated draft\n    shift+\u2190 edit last queued message\n\n"
        f"{_CODEX_IDLE_EMPTY}"
    )
    assert say.say("worker", "Correct the old instruction.", control=True, now=True, supersedes=old.stem) == 1
    assert say._record_state(say._read_record(old)) == "delivered"
    assert hc.keys == []
    assert hc.sent == []


@pytest.fixture
def v1_steering(steering_host, monkeypatch):
    hc = steering_host
    hc.members["dev-sol2"] = _member("dev-sol2", status="working", address="t80")
    hc.members["dev-cloud2"] = _member("dev-cloud2", kind="devin", address="t84")
    hc.views["dev-sol2"] = _CODEX_IDLE_EMPTY
    hc.advance = False
    policy = json.loads((Path(__file__).parents[1] / "policy.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(say_routing, "_policy", lambda: policy)
    monkeypatch.setattr(say.seat_memory, "record", lambda *args: {"free_gb": 3.0})
    return hc


def test_cloud_report_to_busy_sol2_steers_without_flags(v1_steering, monkeypatch, capsys):
    hc = v1_steering
    monkeypatch.setattr(hc, "own", lambda: hc.members["dev-cloud2"])
    report = "[team report from dev-cloud2] Q-1954 cloud checks finished."
    hc.on_send = lambda name: hc.views.update({
        name: f'\u203a <hc from="t84">{report}</hc>\n\n{_CODEX_IDLE_EMPTY}',
    })
    assert say.say("sol2", report) == 0
    assert hc.checked == [{"if_status": "working"}]
    assert capsys.readouterr().out.endswith("steered\n")


def test_astra_message_to_busy_deep_astra_steers_without_flags(v1_steering, monkeypatch, capsys):
    """A persistent deep Astra turn can run for hours, so a queued correction
    may never land (19 Dec: Astra's Q-1816 HOLD sat in its queue)."""
    hc = v1_steering
    hc.members["dev-sol-orch"] = _member("dev-sol-orch", status="idle", address="t8m")
    hc.members["dev-astra-deep"] = host.Member(
        name="dev-astra-deep", team="dev", role="astra-deep", kind="codex", status="working",
        cwd=r"C:\repo", address="t94", session_id=None, session_reason=None, focused=None, turn=4)
    hc.views["dev-astra-deep"] = _CODEX_IDLE_EMPTY
    monkeypatch.setattr(hc, "own", lambda: hc.members["dev-sol-orch"])
    note = "[team from dev-sol-orch] Q-1816 HOLD: isolate the measured inputs before the replay."
    hc.on_send = lambda name: hc.views.update({
        name: f'› <hc from="t8m">{note}</hc>\n\n{_CODEX_IDLE_EMPTY}',
    })
    assert say.say("astra-deep", note) == 0
    assert hc.checked == [{"if_status": "working"}]
    assert capsys.readouterr().out.endswith("steered\n")


@pytest.mark.parametrize(
    "sender,advance,source",
    [("dev-codex", False, "local report"), ("dev-cloud2", True, "cloud finish")],
)
def test_idle_report_observes_one_turn_or_flags_once_without_resending(
    v1_steering, monkeypatch, sender, advance, source,
):
    hc = v1_steering
    member = hc.members["dev-sol2"]
    member["status"] = "idle"
    monkeypatch.setattr(hc, "own", lambda: hc.members[sender])
    checks = []
    monkeypatch.setattr(say.handoff_check, "launch", lambda path, check: checks.append((path, check)))

    report = f"[team report from {sender}] Q-1965 finished."
    assert say.say("sol2", report) == 1
    assert len(checks) == len(hc.sent) == 1
    path, check = checks[0]
    assert check["source"] == source
    assert json.loads(path.read_text(encoding="utf-8"))["state"] == "accepted"

    now = check["sent_at"]
    alerts = []
    def sleep(seconds):
        nonlocal now
        assert alerts == []
        now += seconds
        if advance:
            member["turn"] = check["turn"] + 1

    for _ in range(2):
        say.handoff_check.observe(
            path, check, detected=hc, clock=lambda: now, sleep=sleep,
            notify=lambda target, message, claim_enter: alerts.append((now, target, message)),
        )
    observed = json.loads((path.parent / "handoff-checks" / path.name).read_text(encoding="utf-8"))
    if advance:
        assert observed["outcome"] == "started"
        assert now < check["sent_at"] + 60
        assert alerts == []
    else:
        assert observed["outcome"] == "flagged"
        assert [(when, target) for when, target, _ in alerts] == [(check["sent_at"] + 60, "lead")]
        assert path.stem in alerts[0][2]
    assert len(hc.sent) == 1
    assert hc.keys == []


@pytest.mark.parametrize("finished_on_first_poll", [False, True])
def test_cloud_finish_checks_the_idle_parent_without_a_second_cloud_send(
    v1_steering, monkeypatch, finished_on_first_poll,
):
    hc = v1_steering
    child = hc.members["dev-cloud2"]
    parent = hc.members["dev-sol2"]
    hc.views["dev-cloud2"] = (Path(__file__).parent / "fixtures" / "q1858-devin-idle.txt").read_text(encoding="utf-8")
    monkeypatch.setattr(hc, "own", lambda: parent)
    monkeypatch.setattr(say.team_structure, "cloud_pane_problem", lambda *args: None)
    hc.advance = True
    checks = []
    monkeypatch.setattr(say.handoff_check, "launch", lambda path, check: checks.append((path, check)))

    assert say.say("cloud2", "Cloud finish probe") == 0
    assert len(checks) == len(hc.sent) == 1
    path, check = checks[0]
    assert check["child"] == child["name"]
    assert check["recipient"] == parent["name"]
    assert check["source"] == "cloud finish"

    assert check["parent_at_dispatch"]["turn"] == parent["turn"]
    child.update(status="idle" if finished_on_first_poll else "working", turn=check["child_turn"] + 1)
    parent["status"] = "idle"
    now = check["sent_at"]
    alerts = []
    def sleep(seconds):
        nonlocal now
        now += seconds
        child["status"] = "idle"

    say.handoff_check.observe_cloud_finish(
        path, check, detected=hc, clock=lambda: now, sleep=sleep,
        notify=lambda target, message, claim_enter: alerts.append((now, target, message)),
    )
    elapsed = 60 if finished_on_first_poll else 70  # one 10 s poll later
    assert [(round(when - check["sent_at"]), target) for when, target, _ in alerts] == [(elapsed, "lead")]
    assert path.stem in alerts[0][2]
    assert len(hc.sent) == 1
    assert hc.keys == []


@pytest.mark.parametrize("scenario", ["exact", "sender-replaced", "foreign", "missing", "busy", "existing-draft", "receiver-replaced-before-send", "receiver-pid-before-send"])
def test_detached_handoff_uses_verified_sender_then_real_notification_transport(
    monkeypatch, tmp_path, scenario,
):
    terminal_pid = os.getpid() + 100000
    terminals = {
        address: {"address": address, "pid": terminal_pid + i, "created_ms": 1, "state": "live",
                  "labels": {"team": "dev", "role": role}, "turn": 4,
                  "status": {"app": "codex", "state": "idle"}}
        for i, (address, role) in enumerate((("t80", "sol2"), ("t7z", "sol1"), ("t7y", "sol-orch")))
    }
    calls = []
    screen = (f"\u203a existing operator draft\n\n{_CODEX_STATUS}"
              if scenario == "existing-draft" else _CODEX_IDLE_EMPTY)
    sent_draft = ""

    class DetachedHost(host.HcHost):
        def _detail(self, address):
            return terminals[address]

        def all_members(self):
            members = super().all_members()
            for member in members:
                if member["name"] == "dev-sol-orch":
                    member["session_id"] = "isolated-alert"
            return members

        def send_checked(self, name, text, **kwargs):
            if scenario == "receiver-replaced-before-send":
                terminals["t7y"]["created_ms"] += 1
            elif scenario == "receiver-pid-before-send":
                terminals["t7y"]["pid"] += 1
            return super().send_checked(name, text, **kwargs)

        def _run(self, *args, **kwargs):
            nonlocal screen, sent_draft
            if args[0] == "ls":
                data = {"terminals": [{"address": address} for address in terminals]}
            elif args[0] == "read":
                data = {"text": screen, "complete": True, "how": "screen"}
            else:
                calls.append(args)
                if args[0] == "send":
                    if scenario == "busy":
                        terminals["t7y"]["status"]["state"] = "working"
                    if "--if" in args:
                        wanted = args[args.index("--if") + 1]
                        if terminals["t7y"]["status"]["state"] != wanted:
                            data = {"error": {"kind": "status_mismatch", "message": "status changed"}}
                            return subprocess.CompletedProcess(args, 3, json.dumps(data), "")
                    sender = "t81 dev-opencode" if scenario == "foreign" else "t80 dev-sol2"
                    sent_draft = f'\u203a <hc from="{sender}">{args[2]}</hc>'
                    if scenario != "missing":
                        screen = f"{sent_draft}\n\n{_CODEX_STATUS}"
                    if scenario == "exact":
                        terminals["t7y"]["turn"] = 5
                        terminals["t7y"]["status"]["state"] = "working"
                        screen = _CODEX_IDLE_EMPTY
                        data = {"turn": 4, "started": True, "status": "working"}
                    else:
                        data = {"started": None, "status": "idle"}
                else:
                    raise AssertionError(f"unexpected key transport: {args}")
            return subprocess.CompletedProcess(args, 0, json.dumps(data), "")

    detected = DetachedHost("t80")
    parents = {os.getpid(): terminal_pid}
    monkeypatch.setattr(host, "_process_parents", lambda: parents)
    monkeypatch.setattr(host, "_detached_shell_hint", lambda _: "")
    now = 100.0

    def ready():
        parents.clear()
        with pytest.raises(host.IdentityError):
            detected.own()
        if scenario == "sender-replaced":
            terminals["t80"]["created_ms"] += 1

    def sleep(seconds):
        nonlocal now
        now += seconds

    path = tmp_path / "report.json"
    check = {"recipient": "dev-sol1", "sender": "dev-sol2", "source": "local report",
             "sent_at": 100.0, "flag_to": "sol-orch", "address": "t7z", "created_ms": 1, "turn": 4}
    say.handoff_check.run(path, check, detected=detected, ready=ready, clock=lambda: now, sleep=sleep)
    parents[os.getpid()] = terminal_pid
    say.handoff_check.run(path, check, detected=detected, ready=ready, clock=lambda: now, sleep=sleep)
    receipt = json.loads((tmp_path / "handoff-checks" / path.name).read_text(encoding="utf-8"))
    assert receipt["outcome"] == "flagged"
    assert receipt["observed_at"] == 160
    if scenario == "sender-replaced":
        assert calls == []
        assert receipt["notification"] == "failed"
        assert "sender terminal changed" in receipt["notification_reason"]
    elif scenario in {"existing-draft", "receiver-replaced-before-send", "receiver-pid-before-send"}:
        assert calls == []
        assert receipt["notification"] == "pending"
    else:
        assert len(calls) == 1
        assert calls[0][:2] == ("send", "t7y")
        assert "--if" in calls[0]
        assert "Idle hand-off report" in calls[0][2]
        assert "notification_enter_attempted" not in receipt
        if scenario == "exact":
            assert receipt["notification"] == "delivered"
        elif scenario == "busy":
            assert receipt["notification"] == "pending"
            assert "status_mismatch" in receipt["notification_reason"]
        else:
            assert receipt["notification"] == "uncertain"



@pytest.mark.parametrize("scenario", [
    "exact", "other-sender", "edit", "space-edit", "new-session", "new-turn", "busy",
    "popup", "no-session", "changed-on-recheck", "lost-press", "concurrent-replay",
])
def test_t80_kept_report_submits_only_its_exact_unchanged_idle_draft(
    v1_steering, monkeypatch, scenario,
):
    hc = v1_steering
    astra = _member("dev-sol-orch", address="t7y")
    hc.members["dev-sol-orch"] = astra
    monkeypatch.setattr(hc, "own", lambda: astra)
    recipient = hc.members["dev-sol2"]
    recipient.update(status="idle", session_id=None if scenario == "no-session" else "isolated-q1968", created_ms=42, pid=7)
    checks = []
    monkeypatch.setattr(say.handoff_check, "launch", lambda path, check: checks.append(path))
    report = ("[team report from dev-sol-orch] Q-1965 live 20bcb54. Q-1966 reviewed PASS and merged abbde10. "
              "Record the full seat RAM measurement once a normal v1 relaunch uses the new overrides, "
              "no forced restart. Keep Q-1965 live trial separate and ensure Q-1967 receipt handoff starts when Cloud1 is free.")
    middle = " RAM measurement"
    top, tail = report.split(middle, 1)
    draft = f'\u203a <hc from="t7y dev-sol-orch">{top}\n  {middle.strip()}{tail}</hc>'
    reads = 0

    def on_send(name):
        nonlocal draft
        if scenario == "other-sender":
            draft = draft.replace("t7y dev-sol-orch", "t81 dev-opencode")
        if scenario == "edit":
            draft = draft.replace("Cloud1", "Cloud2")
        if scenario == "space-edit":
            draft = draft.replace("RAM measurement", "RAM  measurement")
        if scenario == "new-session":
            recipient["session_id"] = "different-session"
        if scenario == "new-turn":
            recipient["turn"] += 1
        if scenario == "busy":
            recipient["status"] = "working"
        hc.views[name] = f"{draft}\n\n{_CODEX_STATUS}"
        if scenario == "popup":
            hc.views[name] += "\nApprove this action?"

    def read(name, lines):
        nonlocal reads
        if hc.sent:
            reads += 1
        view = hc.views[name]
        if scenario == "changed-on-recheck" and reads == 2:
            view = view.replace("Cloud1", "Cloud2")
        return host.ReadText(view, complete=True, how="screen")

    def press(member, *keys):
        hc.keys.append(list(keys))
        if scenario == "concurrent-replay":
            ((path, current, _),) = say.records_for("dev__sol-orch")
            assert current["idle_enter_attempted"] is True
            state, note, _ = say._deliver(hc, astra, "sol2", report, path, retry=True, roster=hc.members)
            assert (state, note) == ("pending", "delivery in flight")
        if scenario == "lost-press":
            return False
        recipient["status"] = "working"
        hc.views[recipient["name"]] = f"{draft}\n\n{_CODEX_IDLE_EMPTY}"
        return True

    hc.on_send = on_send
    hc.read = read
    hc.press = press
    expected_success = scenario in {"exact", "concurrent-replay"}
    assert say.say("sol2", report) == int(not expected_success)
    assert len(hc.sent) == 1
    (path,) = say._outbox_dir("dev__sol-orch").glob("*.json")
    record = json.loads(path.read_text(encoding="utf-8"))
    assert checks == ([] if expected_success else [path])
    assert record["state"] == ("delivered" if expected_success else "accepted")
    assert hc.keys == ([["enter"]] if scenario in {"exact", "lost-press", "concurrent-replay"} else [])
    if scenario == "lost-press":
        assert record["idle_enter_attempted"] is True
        assert "could not be confirmed" in record["note"]


def test_new_v1_brief_stays_held_even_if_marked_control(v1_steering, monkeypatch, capsys):
    hc = v1_steering
    monkeypatch.setattr(say_routing, "_validate_brief_for_receiver", lambda *args, **kwargs: None)
    assert say.say("sol2", "New brief: read .hx/briefs/example.md", control=True) == 0
    assert capsys.readouterr().out.endswith("queued-busy (worker working; queued until idle)\n")
    assert hc.sent == []


def test_v1_topic_supersession_cancels_only_held_followups_in_the_same_scope(v1_steering, capsys):
    hc = v1_steering
    sender = hc.members["dev-codex"]
    key = say._sender_key(sender)
    def held(body, *, target="dev-sol2", task=None, session_id=None, topic="timing"):
        path = say._write_outbox(key, sender["name"], target, body, body, task_id=task, session_id=session_id, topic=topic)
        say._write_state(path, "queued-busy")
        return path
    old = held("Old timing")
    distinct = [
        held("New brief: read .hx/briefs/example.md"),
        held("[team report from dev-codex] Done."),
        held("Different task", task="Q-999"),
        held("Different session", session_id="session-old"),
        held("Different receiver", target="dev-sol1"),
    ]
    other = say._write_outbox("dev__cloud2", "dev-cloud2", "dev-sol2", "Different sender", "Different sender")
    say._write_state(other, "queued-busy")
    distinct.append(other)
    compatible = [held("Different topic", topic="other"), held("No topic", topic=None)]
    text = "[team from dev-codex] Different topic [team from dev-codex] No topic [team from dev-codex] Updated timing"
    hc.on_send = lambda name: hc.views.update({
        name: f'\u203a <hc from="t9">{text}</hc>\n\n{_CODEX_IDLE_EMPTY}',
    })
    assert say.say("sol2", "Updated timing", topic="timing") == 0
    assert capsys.readouterr().out.endswith("steered\n")
    assert say._record_state(say._read_record(old)) == "cancelled"
    assert all(say._record_state(say._read_record(path)) == "queued-busy" for path in distinct)
    assert all(say._record_state(say._read_record(path)) == "delivered" for path in compatible)


def test_q3478_director_can_correct_a_busy_pod_lead_now(v1_steering, monkeypatch, capsys):
    # 30 Dec 11:24 fault reproduction: the director owned this correction, but
    # --now admitted only the team lead.
    hc = v1_steering
    director = _member("dev-sol-orch", role="sol-orch", status="idle", address="t8m")
    hc.members[director["name"]] = director
    monkeypatch.setattr(hc, "own", lambda: director)
    monkeypatch.setattr(say_routing, "_validate_brief_for_receiver", lambda *args, **kwargs: None)
    brief = "New brief: read .hx/briefs/example.md"
    wire = f"[team from dev-sol-orch] {brief}"
    hc.on_send = lambda name: hc.views.update({
        name: f'\u203a <hc from="t8m">{wire}</hc>\n\n{_CODEX_IDLE_EMPTY}',
    })

    assert say.say("sol2", brief, now=True) == 0

    assert hc.checked == [{"if_status": "working"}]
    assert capsys.readouterr().out.endswith("steered\n")


def test_q3478_team_lead_cannot_skip_the_director_for_a_pod_lead_correction(v1_steering, monkeypatch):
    hc = v1_steering
    monkeypatch.setattr(hc, "own", lambda: hc.members["dev-lead"])
    monkeypatch.setattr(say_routing, "_validate_brief_for_receiver", lambda *args, **kwargs: None)

    with pytest.raises(ValueError, match="unauthorized correction"):
        say.say("sol2", "New brief: read .hx/briefs/example.md", now=True)

    assert hc.sent == []
    assert hc.keys == []


def test_q3478_pod_lead_can_queue_a_devin_correction_once_from_an_empty_input(v1_steering, monkeypatch, capsys):
    hc = v1_steering
    monkeypatch.setattr(say.team_structure, "cloud_pane_problem", lambda *args: None)
    monkeypatch.setattr(say, "_denied_line_for", lambda destination: "")
    sol2 = hc.members["dev-sol2"]
    cloud2 = hc.members["dev-cloud2"]
    cloud2.update(status="working", session_reason="agent_session")
    monkeypatch.setattr(hc, "own", lambda: sol2)
    busy = (Path(__file__).parent / "fixtures" / "q1858-devin-busy.txt").read_text(encoding="utf-8")
    hc.views[cloud2["name"]] = busy
    hc.advance = False
    body = "Correct the current job now."
    envelope = f'[team from dev-sol2] {body}'

    def on_send(name):
        hc.views[name] = (
            "⠀⣠ Running tools · 17m 59s (esc twice to interrupt)\n"
            f'❭ <hc from="t80">{envelope}</hc>\n'
            + "─" * 20 + "\nSWE-2 High · bypass"
        )

    def press(member, *keys):
        hc.keys.append(["keys", member["address"], *keys])
        hc.views[member["name"]] = _DEVIN_EMPTY
        return True

    hc.on_send = on_send
    hc.press = press

    assert say.say("cloud2", body, now=True) == 0

    assert len(hc.sent) == 1
    assert hc.sent[0][0] == "dev-cloud2"
    assert hc.keys == [["keys", "t84", "enter"]]
    assert capsys.readouterr().out.endswith("queued\n")


def test_q3478_devin_correction_preserves_a_draft_instead_of_sending(v1_steering, monkeypatch, capsys):
    hc = v1_steering
    monkeypatch.setattr(say.team_structure, "cloud_pane_problem", lambda *args: None)
    monkeypatch.setattr(say, "_denied_line_for", lambda destination: "")
    sol2 = hc.members["dev-sol2"]
    cloud2 = hc.members["dev-cloud2"]
    cloud2.update(status="working", session_id=None, session_reason=None)
    monkeypatch.setattr(hc, "own", lambda: sol2)
    busy = (Path(__file__).parent / "fixtures" / "q1858-devin-busy.txt").read_text(encoding="utf-8")
    hc.views[cloud2["name"]] = busy.replace("Guide Devin while it works", "do not lose this draft")

    assert say.say("cloud2", "Correct the current job now.", now=True) == 1

    assert "composer not empty" in capsys.readouterr().out
    assert hc.sent == []
    assert hc.keys == []


def test_v1_brief_stays_held_if_receiver_starts_work_before_transport(v1_steering, monkeypatch, capsys):
    hc = v1_steering
    hc.members["dev-sol2"]["status"] = "idle"
    monkeypatch.setattr(say_receipts, "_host_status", lambda *args: "working")
    monkeypatch.setattr(say_routing, "_validate_brief_for_receiver", lambda *args, **kwargs: None)
    assert say.say("sol2", "New brief: read .hx/briefs/example.md") == 0
    assert capsys.readouterr().out.endswith("queued-busy (worker working; queued until idle)\n")
    assert hc.sent == []


def test_unrelated_lead_brief_and_cloud_notice_do_not_supersede():
    # Actual records from 2026-12-22 21:35 CET, when the brief was lost.
    older = dict(id="2932f4315d824e1a84baabd65bed900f", sender="dev-lead",
                 target="dev-sol1", created_at="2026-12-22T20:35:26.871765+00:00",
                 body="I played c2bada90: it is right now, thank you all. Please prepare it for main: rebase or merge onto origin/main 08ab9a43 on a branch, confirm your review of the whole Q-2522 to Q-2539 diff (rewards, odds, XP, saves unchanged), and let Devin 1 run the full check once in parallel parts with 8 GB free. Send me the exact commit and the receipt. No merge to main and nothing live; the creator decides. OpenCode 1 is free: next useful line from the entrances of the other forms.",
                 state="queued-busy", auto_supersede=True)
    newer = dict(id="9e595142dcc747e2804858eab70e4284", sender="dev-lead",
                 target="dev-sol1", created_at="2026-12-22T20:35:38.427078+00:00",
                 body="[team from dev-lead] dev-cloud1 (t11q) ended turn 17 and is idle. Its report is on its own screen, it cannot hx say. Read it now with hc read t11q, gate it, and give it the next unit so it is never idle.",
                 state="delivered", delivered=True, auto_supersede=True)
    assert not say._replaces_followup(older, newer)


@pytest.mark.parametrize("confirmed", [True, False])
def test_v1_batches_pending_messages_in_order_once(v1_steering, monkeypatch, confirmed):
    hc = v1_steering
    sender = hc.members["dev-lead"]
    monkeypatch.setattr(hc, "own", lambda: sender)
    key = say._sender_key(sender)
    bodies = ["Earlier instruction for another subject.", "Second instruction.", "Cloud ended turn 17."]
    for body in bodies[:2]:
        path = say._write_outbox(key, sender["name"], "dev-sol2", body, say.with_header(sender["name"], body))
        say._write_state(path, "queued-busy")
    expected = " ".join(say.with_header(sender["name"], body) for body in bodies)
    if confirmed:
        hc.on_send = lambda name: hc.views.update({
            name: f'\u203a <hc from="t24">{expected}</hc>\n\n{_CODEX_IDLE_EMPTY}',
        })
    assert say.say("sol2", bodies[2], topic="stall:cloud2") == (0 if confirmed else 1)
    assert hc.sent == [("dev-sol2", expected)]
    records = say._all_records(key)
    assert len(records) == 3
    assert all(say._record_state(record) == ("delivered" if confirmed else "uncertain") for record in records)
    say.retry_pending()
    assert hc.sent == [("dev-sol2", expected)]


@pytest.fixture
def queued_team(steering_host, monkeypatch, tmp_path):
    hc = steering_host
    for i, member in enumerate(hc.members.values(), 1):
        member.update(created_ms=i, pid=i + 100, session_id=f"sid-{i}", cwd=str(tmp_path))
    monkeypatch.setattr(say_intent, "_jotarium_status", lambda ref: "active")
    worker = hc.members["dev-opencode"]
    worker["status"] = "working"
    hc.views[worker["name"]] = (Path(__file__).parent / "fixtures" / "q1858-opencode-busy.txt").read_text(
        encoding="utf-8")
    assert say.say("opencode", "brief ends here", task="Q-2643") == 0
    assert _record_for(tmp_path)["state"] == "queued-busy"
    assert not hc.sent
    hc.own = lambda: hc.members["dev-lead"]
    worker["status"] = "idle"
    hc.views[worker["name"]] = _OPENCODE_EMPTY
    return hc


def _watch_round():
    from hx.__main__ import main

    assert main(["say", "--drain-queued"]) == 0


def _hold_cloud2_now(v1_steering, monkeypatch, tmp_path, body, *, topic=None, control=False):
    hc = v1_steering
    monkeypatch.setattr(say.team_structure, "cloud_pane_problem", lambda *args: None)
    monkeypatch.setattr(say, "_denied_line_for", lambda destination: "")
    sol2 = hc.members["dev-sol2"]
    cloud2 = hc.members["dev-cloud2"]
    for index, member in enumerate(hc.members.values(), 1):
        member.update(created_ms=index, pid=index + 100,
                      session_id=member.get("session_id") or f"sid-{index}",
                      cwd=str(tmp_path))
    cloud2.update(status="working", session_reason=None)
    hc.views[cloud2["name"]] = '❭ do not lose this draft\n' + "─" * 20 + "\nSWE-2 High"
    monkeypatch.setattr(hc, "own", lambda: sol2)
    assert say.say("cloud2", body, now=True, topic=topic, control=control) == 1
    record = _record_for(tmp_path, body)
    return hc, record


def _cloud2_ready(hc):
    cloud2 = hc.members["dev-cloud2"]
    cloud2.update(status="idle", session_reason=None)
    hc.views[cloud2["name"]] = _DEVIN_EMPTY
    hc.advance = True
    hc.own = lambda: hc.members["dev-lead"]


def test_q3478_urgent_wait_start_is_written_once_and_never_advanced(v1_steering, monkeypatch, tmp_path):
    hc, record = _hold_cloud2_now(
        v1_steering, monkeypatch, tmp_path, "Correct course now.", topic="course")
    assert record["now"] is True
    assert record.get("waiting_since")

    path = say._outbox_dir(record["sender_key"]) / (record["id"] + ".json")
    original = "2026-12-30T10:46:00+00:00"
    waiting = record["waiting_since"]
    say._write_state(path, "queued-busy", queued_at=original, waiting_since="2026-12-30T11:30:00+00:00")
    say._write_state(path, "queued-busy", queued_at="2026-12-30T11:31:00+00:00")
    later = say._read_record(path)
    assert later["queued_at"] == original
    assert later["waiting_since"] == waiting


def test_q3484_drain_never_recovers_a_waiting_real_control_when_the_input_clears(v1_steering, monkeypatch, tmp_path):
    hc, record = _hold_cloud2_now(
        v1_steering, monkeypatch, tmp_path, "Correct course now.", topic="course")
    path = say._outbox_dir(record["sender_key"]) / (record["id"] + ".json")
    say._write_state(path, "queued-busy", queued_at=record["waiting_since"])
    _cloud2_ready(hc)

    _watch_round()

    assert hc.sent == []
    saved = say._read_record(say._outbox_dir(record["sender_key"]) / (record["id"] + ".json"))
    assert saved["state"] == "queued-busy"
    assert "expiry_notice" not in saved


def test_q3478_delivery_rechecks_correction_ownership(v1_steering, monkeypatch, tmp_path):
    hc, record = _hold_cloud2_now(
        v1_steering, monkeypatch, tmp_path, "Correct course now.", topic="course")
    hc.members["dev-sol2"]["role"] = "cloud2"
    _cloud2_ready(hc)

    _watch_round()

    path = say._outbox_dir(record["sender_key"]) / (record["id"] + ".json")
    final = say._read_record(path)
    assert hc.sent == []
    assert final["state"] == "failed"
    assert "unauthorized correction" in str(final.get("note"))


def test_q3478_urgent_same_topic_replaces_the_older_control_without_duplication(v1_steering, monkeypatch, tmp_path):
    hc, first = _hold_cloud2_now(
        v1_steering, monkeypatch, tmp_path, "First correction.", topic="course", control=True)
    hc.views["dev-cloud2"] = _DEVIN_EMPTY
    hc.advance = True

    assert say.say("cloud2", "Replacement correction.", now=True, topic="course", control=True) == 0

    first_path = say._outbox_dir(first["sender_key"]) / (first["id"] + ".json")
    assert say._read_record(first_path)["state"] == "cancelled"
    assert len(hc.sent) == 1
    assert "Replacement correction." in hc.sent[0][1]


@pytest.fixture
def reporting_pod(v1_steering, monkeypatch, tmp_path):
    hc = v1_steering
    hc.members["dev-sol-orch"] = _member("dev-sol-orch", address="t41")
    for i, member in enumerate(hc.members.values(), 1):
        member.update(created_ms=i, pid=i + 100, session_id=f"sid-{i}", cwd=str(tmp_path))
    hc.members["dev-sol-orch"]["session_reason"] = "v2 binding"
    hc.own = lambda: hc.members["dev-sol2"]
    monkeypatch.setattr(say_replay, "_WAIT_SECONDS", 0)
    monkeypatch.setattr(say.say_proof, "_log", lambda *_: None)
    monkeypatch.setattr(say, "_wait_bound_codex", lambda *args, **kwargs: ("submitted", None))
    return hc


@pytest.mark.parametrize("reason", ["delivery in flight", "composer not empty"])
def test_report_reaches_its_director_once_after_sender_stops(reporting_pod, monkeypatch, tmp_path, reason):
    hc = reporting_pod
    report = "[team report from dev-sol2] STATUS: done. Q-3060"
    with monkeypatch.context() as held:
        if reason == "delivery in flight":
            held.setattr(say, "_admit_delivery", lambda *args, **kwargs: (False, reason))
        else:
            hc.views["dev-sol-orch"] = _CODEX_FOREIGN_DRAFT
        assert say.say("sol-orch", report) == 0
        first = _record_for(tmp_path, report)
        assert first["note"] == reason
        assert not hc.sent
        hc.own = lambda: hc.members["dev-lead"]
        _watch_round()
        assert not hc.sent and not hc.keys
    hc.views["dev-sol-orch"] = _CODEX_IDLE_EMPTY
    hc.members["dev-sol-orch"]["status"] = "working"
    _watch_round()
    assert not hc.sent
    hc.members["dev-sol-orch"]["status"] = "idle"
    _watch_round()
    _watch_round()
    assert hc.sent == [("dev-sol-orch", report)]
    last = _record_for(tmp_path, report)
    assert last["id"] == first["id"] and last["state"] == "delivered"
    assert last["sender"] == "dev-sol2" and last["carried_by"] == "dev-lead"


@pytest.mark.parametrize("change", ["sender", "receiver", "age", "ttl", "control"])
def test_watch_respects_report_bounds(reporting_pod, tmp_path, change):
    hc = reporting_pod
    report = "[team report from dev-sol2] STATUS: done. Q-3060"
    hc.views["dev-sol-orch"] = _CODEX_FOREIGN_DRAFT
    say.say("sol-orch", report, control=change == "control")
    first = _record_for(tmp_path, report)
    if change == "control":
        assert first["state"] == "pending"
    else:
        assert first["state"] == "queued-busy"
    if change in {"sender", "receiver"}:
        hc.members["dev-sol2" if change == "sender" else "dev-sol-orch"]["session_id"] = "replacement"
    if change in {"age", "ttl"}:
        path = say._outbox_dir(first["sender_key"]) / (first["id"] + ".json")
        past = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=35)
        first["created_at" if change == "age" else "expires_at"] = past.isoformat()
        path.write_text(json.dumps(first), encoding="utf-8")
    hc.own = lambda: hc.members["dev-lead"]
    hc.views["dev-sol-orch"] = _CODEX_IDLE_EMPTY
    _watch_round()
    _watch_round()
    assert not hc.sent and not hc.keys


def test_watch_does_not_repeat_a_lead_report_without_a_receipt(reporting_pod, monkeypatch, tmp_path):
    hc = reporting_pod
    hc.members["dev-lead"].update(kind="codex", session_reason="v2 binding")
    hc.own = lambda: hc.members["dev-sol-orch"]
    report = "[team report from dev-sol-orch] STATUS: done. Q-3060"
    with monkeypatch.context() as held:
        held.setattr(say, "_admit_delivery", lambda *args, **kwargs: (False, "delivery in flight"))
        assert say.say("lead", report) == 0
    assert not hc.sent
    hc.own = lambda: hc.members["dev-lead"]
    monkeypatch.setattr(say, "_wait_bound_codex", lambda *args, **kwargs: ("uncertain", "receipt lost"))
    first = _record_for(tmp_path, report)
    path = say._outbox_dir(first["sender_key"]) / (first["id"] + ".json")
    assert say._claim(path) == "claimed"
    try:
        _watch_round()
        assert not hc.sent
    finally:
        say._release_claim(path)
    _watch_round()
    _watch_round()
    assert hc.sent == [("dev-lead", report)]
    assert _record_for(tmp_path, report)["state"] == "accepted"


def _finished_record(age=80, state="delivered"):
    path = say._write_outbox("dev__codex", "dev-codex", "dev-opencode", "past", "[team from dev-codex] past")
    say._write_state(path, state)
    stamp = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=age)).isoformat()
    row = dict(say._read_record(path), updated_at=stamp, created_at=stamp, delivered_at=stamp)
    path.write_text(json.dumps(row), encoding="utf-8")
    return path


def test_send_reads_unchanged_siblings_once(steering_host, monkeypatch):
    history = _finished_record()
    read = say.say_outbox._read_record
    reads = []

    def observe(path):
        reads.append(path)
        return read(path)

    monkeypatch.setattr(say.say_outbox, "_read_record", observe)
    steering_host.views["dev-opencode"] = _OPENCODE_EMPTY
    assert say.say("opencode", "another brief") == 0
    assert len(steering_host.sent) == 1
    assert history.exists()
    assert reads.count(history) == 1


def test_send_reloads_changed_sibling(steering_host):
    history = _finished_record()
    with say.say_outbox.command_reads():
        assert say._all_records("dev__codex")[0]["state"] == "delivered"
        say._write_state(history, "cancelled")
        assert say._all_records("dev__codex")[0]["state"] == "cancelled"


def test_send_skips_indexed_history_but_checks_newer_and_explicit(steering_host, monkeypatch):
    from hx import say_queue

    older, newer, explicit, changed = [_finished_record(1) for _ in range(4)]
    say._write_state(newer, "delivered", created_at=(datetime.datetime.now(datetime.timezone.utc)
                                                   + datetime.timedelta(hours=1)).isoformat())
    say._write_state(explicit, "delivered", supersedes="a" * 32)
    index = say_queue.Index(older.parent.parent, "dev")
    assert not list(index.queued(older.parent))
    index.save()
    say._write_state(changed, "uncertain")
    read = say.say_outbox._read_record
    reads = []

    def observe(path):
        reads.append(path)
        return read(path)

    monkeypatch.setattr(say.say_outbox, "_read_record", observe)
    steering_host.views["dev-opencode"] = _OPENCODE_EMPTY
    assert say.say("opencode", "another brief") == 0
    assert len(steering_host.sent) == 1
    assert older not in reads
    assert all(reads.count(p) == 1 for p in (newer, explicit, changed))


def test_watch_archives_finished_only_once_an_hour(queued_team, tmp_path):
    queued_team.members["dev-opencode"]["status"] = "working"
    keep = [_finished_record(71), _finished_record(state="uncertain"), _finished_record(state="accepted")]
    old = [_finished_record(state=s) for s in ("delivered", "swept", "expired", "failed", "cancelled")]
    expected = {path.name: path.read_bytes() for path in old}
    archive = tmp_path / ".hx" / "outbox-archive" / "dev__codex"
    _watch_round()
    assert all(p.exists() for p in keep)
    assert all(not p.exists() for p in old)
    assert {p.name: p.read_bytes() for p in archive.glob("*.json")} == expected
    arrived = _finished_record()
    _watch_round()
    assert arrived.exists()
    past = time.time() - 3601
    os.utime(tmp_path / ".hx" / "drain-dev.archive", (past, past))
    _watch_round()
    assert (archive / arrived.name).exists()


def test_q3484_unnotified_expiry_is_not_archived(queued_team, tmp_path):
    path = _finished_record(state="expired")
    row = dict(say._read_record(path))
    row["expiry_notice"] = {"state": "needed", "reason": "expired test"}
    path.write_text(json.dumps(row), encoding="utf-8")

    _watch_round()

    assert path.exists()


def test_watch_archive_skips_claims_and_collisions(queued_team, tmp_path):
    claimed, collision = _finished_record(), _finished_record()
    archive = tmp_path / ".hx" / "outbox-archive" / "dev__codex" / collision.name
    archive.parent.mkdir(parents=True)
    archive.write_text("original", encoding="utf-8")
    assert say._claim(claimed) == "claimed"
    _watch_round()
    assert claimed.exists() and collision.exists()
    assert archive.read_text(encoding="utf-8") == "original"


def test_archived_id_still_visible_without_resend(steering_host, tmp_path, capsys):
    old = _finished_record()
    archived = tmp_path / ".hx" / "outbox-archive" / "dev__codex" / old.name
    archived.parent.mkdir(parents=True)
    old.rename(archived)
    saved = archived.read_bytes()
    assert say.retry_pending(record_id=old.stem, list_only=True) == 0
    assert "delivered" in capsys.readouterr().out
    assert say.cancel(old.stem) == 1
    assert "delivered records cannot be cancelled" in capsys.readouterr().err
    assert not steering_host.sent and archived.read_bytes() == saved


def test_archived_durable_id_never_resent(steering_host, tmp_path):
    path = say._write_outbox("dev__codex", "dev-codex", "dev-lead", "finished", "[team from dev-codex] finished")
    say._write_state(path, "delivered")
    archived = tmp_path / ".hx" / "outbox-archive" / "dev__codex" / path.name
    archived.parent.mkdir(parents=True)
    path.rename(archived)
    assert say.say("lead", "finished", delivery_id=path.stem) == 0
    assert not steering_host.sent and not path.exists()


def test_watch_round_starts_idle_opencode_once(queued_team, tmp_path):
    hc = queued_team
    text = _record_for(tmp_path)["text"]
    _watch_round()
    assert hc.sent == [("dev-opencode", text)]
    assert text == "[team from dev-codex] brief ends here"
    assert _record_for(tmp_path)["carried_by"] == "dev-lead"
    assert _record_for(tmp_path)["state"] == "delivered"
    _watch_round()
    assert len(hc.sent) == 1


@pytest.mark.parametrize("watch_first", [False, True])
def test_watch_races_pending_under_same_claim(queued_team, tmp_path, monkeypatch, capsys, watch_first):
    hc = queued_team
    admit = say._admit_delivery
    younger = say._write_outbox("dev__codex", "dev-codex", "dev-opencode", "Next",
                                "[team from dev-codex] Next", session_id=hc.members["dev-opencode"]["session_id"])
    say._write_state(younger, "queued-busy")

    def run(watch):
        hc.own = lambda: hc.members["dev-lead" if watch else "dev-codex"]
        return _watch_round() if watch else say.retry_pending()

    def compete(*args, **kwargs):
        monkeypatch.setattr(say, "_admit_delivery", admit)
        own = hc.own
        run(not watch_first)
        hc.own = own
        return admit(*args, **kwargs)

    monkeypatch.setattr(say, "_admit_delivery", compete)
    run(watch_first)
    assert "delivery in flight" in capsys.readouterr().out
    assert say._read_record(younger)["state"] == "queued-busy"
    assert len(hc.sent) == 1
    assert _record_for(tmp_path)["state"] == "delivered"


@pytest.mark.parametrize("status", ["done", "cancelled"])
def test_watch_finished_task_never_sent(queued_team, tmp_path, monkeypatch, status):
    monkeypatch.setattr(say_intent, "_jotarium_status", lambda ref: status)
    _watch_round()
    assert queued_team.sent == queued_team.keys == []
    record = _record_for(tmp_path)
    assert record["state"] == "expired"
    assert f"Q-2643 is {status}" in record["note"]


def test_watch_names_missing_sender_and_expires(queued_team, tmp_path, capsys):
    del queued_team.members["dev-codex"]
    _watch_round()
    assert "missing sender dev-codex" in capsys.readouterr().out
    assert _record_for(tmp_path)["state"] == "expired"
    assert queued_team.sent == queued_team.keys == []


def test_watch_other_project_first_and_restores_root(queued_team, tmp_path, monkeypatch):
    hc = queued_team
    other = tmp_path / "second"
    worker = hc.members["dev-opencode"]
    worker.update(cwd=str(other), status="working")
    hc.views[worker["name"]] = (Path(__file__).parent / "fixtures" / "q1858-opencode-busy.txt").read_text(
        encoding="utf-8")
    with monkeypatch.context() as patch:
        patch.setenv("HX_PROJECT_ROOT", str(other))
        assert say.say("opencode", "second project", task="Q-2653") == 0
    path = next(other.rglob(_record_for(other, "second project")["id"] + ".json"))
    earlier = datetime.datetime.fromisoformat(_record_for(tmp_path)["created_at"]) - datetime.timedelta(seconds=1)
    say._write_state(path, "queued-busy", created_at=earlier.isoformat())
    worker["status"] = "idle"
    hc.views[worker["name"]] = _OPENCODE_EMPTY
    roots = []
    hc.on_send = lambda name: roots.append(say.paths.project_root())
    _watch_round()
    assert hc.sent == [(worker["name"], "[team from dev-lead] second project")]
    assert roots == [other]
    assert say.paths.project_root() == tmp_path
    _watch_round()
    assert hc.sent[-1] == (worker["name"], "[team from dev-codex] brief ends here")


@pytest.mark.parametrize("old_session", ["previous", None])
def test_watch_stale_record_cannot_block_new_brief(queued_team, tmp_path, old_session):
    record = _record_for(tmp_path)
    old = dict(record, id="a" * 32, session_id=old_session, created_at="2026-01-01T00:00:00Z")
    old.pop("queued_receiver")
    old.pop("queued_sender")
    path = next(tmp_path.rglob(record["id"] + ".json")).with_name(old["id"] + ".json")
    path.write_text(json.dumps(old), encoding="utf-8")
    _watch_round()
    expired = json.loads(path.read_text(encoding="utf-8"))
    assert expired["state"] == "expired" and "session" in expired["note"]
    assert queued_team.sent == [("dev-opencode", record["text"])]


def test_watch_claim_that_goes_stale_is_reconciled_without_replay(queued_team, tmp_path):
    path = next(tmp_path.rglob(_record_for(tmp_path)["id"] + ".json"))
    assert say._claim(path) == "claimed"
    _watch_round()
    claim = say.say_outbox._claim_path(path)
    past = time.time() - say.say_outbox.CLAIM_STALE_SECONDS - 1
    os.utime(claim, (past, past))
    _watch_round()
    assert say._read_record(path)["state"] == "uncertain"
    assert not queued_team.sent


def test_watch_unchanged_hold_silent_and_no_redelivery(queued_team, monkeypatch, capsys):
    hc = queued_team
    calls = []
    deliver = say._deliver

    def observe(*args, **kwargs):
        calls.append(args[4])
        return deliver(*args, **kwargs)

    monkeypatch.setattr(say, "_deliver", observe)

    def pressure(name):
        print("pressure warning", file=sys.stderr)
        return True

    monkeypatch.setattr(say, "_under_pressure", pressure)
    capsys.readouterr()
    _watch_round()
    assert "pressure" in capsys.readouterr().out
    _watch_round()
    assert len(calls) == 1
    assert capsys.readouterr() == ("", "")
    hc.members["dev-opencode"]["turn"] += 1
    _watch_round()
    assert len(calls) == 2
    assert not hc.sent


@pytest.mark.parametrize("change", ["roster", "record"])
def test_watch_expiry_rechecks_under_claim(queued_team, tmp_path, monkeypatch, change):
    hc = queued_team
    team = hc.team
    record = _record_for(tmp_path)
    path = next(tmp_path.rglob(record["id"] + ".json"))
    sender = hc.members.pop("dev-codex")

    def refresh(prefix):
        if say._claim_path(path).exists():
            if change == "roster":
                hc.members["dev-codex"] = sender
            else:
                say._write_state(path, "delivered")
        return team(prefix)

    monkeypatch.setattr(hc, "team", refresh)
    _watch_round()
    assert say._read_record(path)["state"] == ("queued-busy" if change == "roster" else "delivered")
    assert not say._claim_path(path).exists()
    assert not hc.sent


def test_watch_detects_supersession_during_admission(queued_team, tmp_path, monkeypatch):
    record = _record_for(tmp_path)
    admit = say._admit_delivery

    def supersede(*args, **kwargs):
        say._write_outbox("dev__codex", "dev-codex", "dev-opencode", "Next",
                          "[team from dev-codex] Next", supersedes=record["id"])
        return admit(*args, **kwargs)

    monkeypatch.setattr(say, "_admit_delivery", supersede)
    _watch_round()
    assert not queued_team.sent
    assert _record_for(tmp_path)["state"] == "cancelled"


def test_watch_rescans_changed_file_but_skips_untouched_history(queued_team, tmp_path, monkeypatch):
    hc = queued_team
    worker = hc.members["dev-opencode"]
    worker["status"] = "working"
    old = say._write_outbox("dev__codex", "dev-codex", worker["name"], "old", "[team from dev-codex] old")
    say._write_state(old, "delivered")
    other = say._write_outbox("dev__codex", "dev-codex", worker["name"], "next", "[team from dev-codex] next",
                              session_id=worker["session_id"])
    _watch_round()
    say._write_state(other, "queued-busy")
    read = say.say_outbox._read_record
    reads = []

    def observe(path):
        reads.append(path)
        return read(path)

    monkeypatch.setattr(say.say_outbox, "_read_record", observe)
    _watch_round()
    assert other in reads and old not in reads
    assert not hc.sent


def test_watch_unreadable_session_recovers(queued_team, tmp_path, monkeypatch):
    worker = queued_team.members["dev-opencode"]
    with monkeypatch.context() as patch:
        patch.setitem(worker, "session_id", None)
        patch.setattr(say, "_deliver", lambda *a, **k: pytest.fail("unreadable seat"))
        _watch_round()
        assert _record_for(tmp_path)["state"] == "queued-busy"
    _watch_round()
    assert len(queued_team.sent) == 1


def test_watch_rechecks_identity_under_claim(queued_team, monkeypatch):
    claim = say._claim

    def replace_before_claim(path):
        say._write_state(path, "queued-busy", text="[team from dev-lead] changed")
        return claim(path)

    monkeypatch.setattr(say, "_claim", replace_before_claim)
    _watch_round()
    assert queued_team.sent == queued_team.keys == []


def test_watch_cannot_be_run_by_worker(queued_team):
    from hx import say_replay

    queued_team.own = lambda: queued_team.members["dev-codex"]
    with pytest.raises(ValueError, match="requires the team lead"):
        say_replay.drain_queued(_deliver=say._deliver)
    assert queued_team.sent == queued_team.keys == []


def test_watch_uncertain_attempt_never_replayed(queued_team, tmp_path):
    from hx.__main__ import main

    hc = queued_team

    def interrupted(name):
        raise TimeoutError("transport reply lost")

    hc.on_send = interrupted
    assert main(["say", "--drain-queued"]) == 1
    assert _record_for(tmp_path)["state"] == "uncertain"
    _watch_round()
    assert len(hc.sent) == 1


def test_watch_finished_pointer_without_explicit_task(queued_team, monkeypatch, tmp_path):
    record = _record_for(tmp_path)
    path = next(tmp_path.rglob(record["id"] + ".json"))
    brief = tmp_path / ".hx" / "briefs" / "Q-2643.md"
    brief.parent.mkdir(exist_ok=True)
    brief.write_text("Jotarium: Q-2643\n", encoding="utf-8")
    body = f"New brief: read {brief.as_posix()} and do exactly that."
    say._write_state(path, "queued-busy", task_id=None, body=body, text=say.with_header("dev-codex", body))
    monkeypatch.setattr(say_intent, "_jotarium_status", lambda ref: "done" if ref == "Q-2643" else "active")
    _watch_round()
    assert say._read_record(path)["state"] == "expired"
    assert queued_team.sent == queued_team.keys == []


@pytest.mark.parametrize("seat", ["dev-codex", "dev-opencode"])
@pytest.mark.parametrize("change", [{"session_id": "replacement"}, {"created_ms": 42}, {"pid": 205}])
def test_watch_rejects_replaced_seat(queued_team, seat, change):
    queued_team.members[seat].update(change)
    _watch_round()
    assert queued_team.sent == queued_team.keys == []


@pytest.mark.parametrize("guard", ["pressure", "admission", "status", "draft"])
def test_watch_holds_then_recovers(queued_team, tmp_path, monkeypatch, guard):
    hc = queued_team
    with monkeypatch.context() as patch:
        if guard == "pressure":
            patch.setattr(say, "_under_pressure", lambda name: True)
        elif guard == "admission":
            patch.setattr(say, "_admit_delivery", lambda *a, **k: (False, "compaction active"))
        elif guard == "status":
            patch.setattr(say_intent, "_jotarium_status", lambda ref: None)
        else:
            screens = iter([_OPENCODE_EMPTY, "┃  unsent draft\nBuild · opencode"])
            patch.setattr(hc, "read", lambda *a, **k: host.ReadText(next(screens), complete=True, how="screen"))
        _watch_round()
    assert hc.sent == hc.keys == []
    assert _record_for(tmp_path)["state"] == "queued-busy"
    _watch_round()
    assert len(hc.sent) == 1


@pytest.mark.parametrize("replacement", [False, True])
def test_watch_rechecks_after_refused_send(queued_team, replacement):
    hc = queued_team
    send = hc.send_checked

    def moved(name, text, **kwargs):
        assert kwargs["expected_member"]["session_id"] == hc.members[name]["session_id"]
        hc.send_checked = send
        hc.members[name]["turn"] += 1
        if replacement:
            hc.members[name]["session_id"] = "replacement"
        raise host.SendNotAttempted(host.RECEIVER_MOVED_ON)

    hc.send_checked = moved
    _watch_round()
    assert len(hc.sent) == (0 if replacement else 1)
    assert not hc.keys


def test_watch_oldest_first_across_senders_and_one_per_round(queued_team, tmp_path):
    hc = queued_team
    name = "dev-opencode"
    hc.members[name]["status"] = "working"
    hc.views[name] = (Path(__file__).parent / "fixtures" / "q1858-opencode-busy.txt").read_text(
        encoding="utf-8")
    assert say.say("opencode", "older", task="Q-2653") == 0
    lead = _record_for(tmp_path, "older")
    # The lead directory sorts after dev__codex. Reverse their creation order.
    path = next(tmp_path.rglob(lead["id"] + ".json"))
    earlier = datetime.datetime.fromisoformat(_record_for(tmp_path)["created_at"]) - datetime.timedelta(seconds=1)
    say._write_state(path, "queued-busy", created_at=earlier.isoformat())
    _watch_round()
    assert not hc.sent
    hc.members[name]["status"] = "done"
    hc.views[name] = _OPENCODE_EMPTY
    _watch_round()
    assert hc.sent == [(name, "[team from dev-lead] older")]
    _watch_round()
    assert hc.sent[-1] == (name, "[team from dev-codex] brief ends here")
    assert len(hc.sent) == 2


def test_long_report_pointer_includes_title(tmp_path):
    pointer = say._pointer_message("dev-lead", tmp_path / "report.json", title="Q-2554 supersession report")
    assert "Q-2554 supersession report" in pointer
    assert len(pointer) <= say.POINTER_MAX_CHARS


def test_v1_long_batch_pointer_preserves_all_bodies(v1_steering, monkeypatch):
    hc = v1_steering
    sender = hc.members["dev-lead"]
    monkeypatch.setattr(hc, "own", lambda: sender)
    fixture_root = Path(__file__).resolve().parents[1] / ".hx"
    fixture_root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=fixture_root, prefix="q3269-") as root:
        monkeypatch.setenv("HX_PROJECT_ROOT", root)
        key = say._sender_key(sender)
        bodies = ["Earlier brief " + "x" * 350, "Cloud ended turn 17."]
        path = say._write_outbox(key, sender["name"], "dev-sol2", bodies[0], say.with_header(sender["name"], bodies[0]))
        say._write_state(path, "queued-busy")
        def echo(name):
            wire = hc.sent[-1][1]
            hc.views[name] = f'\u203a <hc from="t24">{wire}</hc>\n\n{_CODEX_IDLE_EMPTY}'
        hc.on_send = echo
        assert say.say("sol2", bodies[1], topic="stall:cloud2") == 0
        assert len(hc.sent) == 1
        assert "batch_messages" in hc.sent[0][1]
        records = say._all_records(key)
        assert any(record.get("batch_messages") == bodies for record in records)
        assert all(say._record_state(record) == "delivered" for record in records)
        say.retry_pending()
        assert len(hc.sent) == 1


def test_v1_batch_the_host_refused_stays_pending_and_arrives_later(v1_steering, monkeypatch):
    """The receiver ended its turn just before the send: nothing went in, so nothing may be lost."""
    hc = v1_steering
    sender = hc.members["dev-lead"]
    monkeypatch.setattr(hc, "own", lambda: sender)
    key = say._sender_key(sender)
    bodies = ["Earlier instruction for another subject.", "Second instruction.", "Cloud ended turn 17."]
    for body in bodies[:2]:
        path = say._write_outbox(key, sender["name"], "dev-sol2", body, say.with_header(sender["name"], body))
        say._write_state(path, "queued-busy")
    accept = hc.send_checked
    monkeypatch.setattr(hc, "send_checked", lambda name, text, **_: {
        "started": False, "status": "idle", "turn": None, "ended": False, "reason": "status_mismatch"})
    assert say.say("sol2", bodies[2], topic="stall:cloud2") == 1
    records = say._all_records(key)
    assert [say._record_state(record) for record in records] == ["pending"] * 3
    assert not any(record.get("batch_messages") or record.get("batch_id") for record in records)

    monkeypatch.setattr(hc, "send_checked", accept)
    expected = " ".join(say.with_header(sender["name"], body) for body in bodies)
    hc.on_send = lambda name: hc.views.update({
        name: f'\u203a <hc from="t24">{hc.sent[-1][1]}</hc>\n\n{_CODEX_IDLE_EMPTY}'})
    say.retry_pending()
    assert hc.sent == [("dev-sol2", expected)]


def test_q3484_forced_ordinary_message_waits_for_idle_then_arrives_once(fake, capsys, tmp_path):
    worker = fake.members["dev-opencode"]
    worker["status"] = "working"
    fake.views[worker["name"]] = (Path(__file__).parent / "fixtures" / "q1858-opencode-busy.txt").read_text(
        encoding="utf-8")

    assert say.say("opencode", "ordinary forced instruction", force=True) == 0

    assert fake.sent == []
    record = _record_for(tmp_path, "ordinary forced instruction")
    assert record["state"] == "queued-busy"
    assert record["forced"] is True
    assert record["control"] is False

    worker["status"] = "idle"
    fake.views[worker["name"]] = _OPENCODE_EMPTY
    assert say.retry_pending_for(fake, worker["name"])["delivered"] == 1
    assert [name for name, _text in fake.sent] == [worker["name"]]
    assert _record_for(tmp_path, "ordinary forced instruction")["state"] == "delivered"
    say.retry_pending_for(fake, worker["name"])
    assert len(fake.sent) == 1


def test_q3484_two_forced_waiting_messages_arrive_oldest_first(fake, capsys, tmp_path):
    worker = fake.members["dev-opencode"]
    worker["status"] = "working"
    fake.views[worker["name"]] = (Path(__file__).parent / "fixtures" / "q1858-opencode-busy.txt").read_text(
        encoding="utf-8")
    assert say.say("opencode", "first forced ordinary", force=True) == 0
    assert say.say("opencode", "second forced ordinary", force=True) == 0
    assert fake.sent == []

    worker["status"] = "idle"
    fake.views[worker["name"]] = _OPENCODE_EMPTY
    assert say.retry_pending_for(fake, worker["name"])["delivered"] == 2

    bodies = [text for _name, text in fake.sent]
    assert bodies == ["[team from dev-codex] first forced ordinary",
                      "[team from dev-codex] second forced ordinary"]


def test_q3484_crash_between_send_and_receipt_never_resends(fake, capsys, tmp_path):
    worker = fake.members["dev-opencode"]
    worker["status"] = "idle"
    fake.views[worker["name"]] = _OPENCODE_EMPTY

    def interrupted(name, text, **kwargs):
        fake.sent.append((name, text))
        raise TimeoutError("transport reply lost")

    fake.send_checked = interrupted
    with pytest.raises(TimeoutError, match="transport reply lost"):
        say.say("opencode", "send once only", force=True)
    assert _record_for(tmp_path, "send once only")["state"] == "uncertain"
    assert len(fake.sent) == 1

    assert say.retry_pending_for(fake, worker["name"])["uncertain"] == 0
    assert len(fake.sent) == 1


def _q3484_control_record(tmp_path, sender, target, *, created_at, control=True, now=False):
    body = "Control: stop Q-3484"
    path = say._write_outbox(
        say._sender_key(sender), sender["name"], target["name"], body,
        say.with_header(sender["name"], body), session_id=target.get("session_id"),
        control=control, now=now)
    say._write_state(path, "queued-busy", created_at=created_at,
                     queued_at=created_at, waiting_since=created_at,
                     queued_receiver=say._queued_identity(target),
                     queued_sender=say._queued_identity(sender))
    return path


def test_q3484_late_control_expires_instead_of_arriving(fake, tmp_path):
    sender = fake.members["dev-codex"]
    target = fake.members["dev-opencode"]
    target["status"] = "idle"
    fake.views[target["name"]] = _OPENCODE_EMPTY
    created = (datetime.datetime.now(datetime.timezone.utc)
               - datetime.timedelta(minutes=10)).isoformat()
    path = _q3484_control_record(tmp_path, sender, target, created_at=created)

    counts = say.retry_pending_for(fake, target["name"])

    assert counts["expired"] == 1
    assert fake.sent == []
    record = say._read_record(path)
    assert record["state"] == "expired"
    assert "control" in record["note"]


def test_q3484_receiver_replacement_gets_no_old_session_message(queued_team, tmp_path):
    queued_team.members["dev-opencode"]["session_id"] = "replacement-session"

    _watch_round()

    assert queued_team.sent == queued_team.keys == []
    assert _record_for(tmp_path)["state"] == "expired"


def test_q3484_narrow_wrapped_devin_bottom_rule_is_the_same_text_box(fake, capsys, monkeypatch):
    full = _DEVIN_FULL_234
    bottom = next(line for line in full.splitlines() if line and set(line.strip()) == {"─"})
    width = 20
    wrapped_bottom = "\n".join(bottom[index:index + width] for index in range(0, len(bottom), width))
    narrow = full.replace(bottom, wrapped_bottom, 1)
    fake.members["dev-lead"]["kind"] = "devin"
    fake.views["dev-lead"] = _DEVIN_IDLE_234
    fake.advance = False
    body = ("Please use the synthetic worktree to review the requested fix, run the "
            "existing local checks, and report the exact outcome with the path to the "
            "saved evidence. Keep this fixture local.")
    denied = ("Denied for you (a denied call cancels your turn): sample-deploy, "
              "sample-push, sample-upload, sample-publish, sample-admin, "
              "sample-install, sample-release, sample-reset, sample-remove")
    monkeypatch.setattr(devin, "pane_denied_line", lambda name: denied)
    fake.on_send = lambda name: fake.views.update({name: narrow})
    def press(member, *keys):
        fake.keys.append(list(keys))
        fake.views["dev-lead"] = _DEVIN_IDLE_234
        return True
    fake.press = press
    assert say.say("lead", body) == 0
    assert fake.keys == [["enter"]]
    assert capsys.readouterr().out.endswith("submitted\n")


def test_q3484_legacy_forced_control_label_never_arrives_automatically(fake, tmp_path):
    sender = fake.members["dev-codex"]
    target = fake.members["dev-opencode"]
    target["status"] = "idle"
    fake.views[target["name"]] = _OPENCODE_EMPTY
    body = "ordinary instruction written before the fix"
    path = say._write_outbox(
        say._sender_key(sender), sender["name"], target["name"], body,
        say.with_header(sender["name"], body), session_id=target.get("session_id"),
        control=True)
    say._write_state(path, "queued-busy",
                     queued_receiver=say._queued_identity(target),
                     queued_sender=say._queued_identity(sender))

    counts = say.retry_pending_for(fake, target["name"])

    assert fake.sent == []
    assert counts["delivered"] == 0
    assert say._read_record(path)["state"] == "queued-busy"

    record = say._read_record(path)
    record["expires_at"] = (datetime.datetime.now(datetime.timezone.utc)
                            - datetime.timedelta(seconds=1)).isoformat()
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    counts = say.retry_pending_for(fake, target["name"])
    assert counts["expired"] == 1
    assert fake.sent == []
    saved = say._read_record(path)
    assert saved["state"] == "expired"
    assert saved["expiry_notice"]["state"] == "needed"


def test_q3484_a_still_waiting_older_message_blocks_a_younger_one(fake, capsys, tmp_path):
    worker = fake.members["dev-opencode"]
    worker["status"] = "idle"
    fake.views[worker["name"]] = _OPENCODE_EMPTY
    sender = fake.members["dev-codex"]
    older = say._write_outbox(
        say._sender_key(sender), sender["name"], worker["name"], "older held ordinary",
        say.with_header(sender["name"], "older held ordinary"), session_id=worker.get("session_id"))
    newer = say._write_outbox(
        say._sender_key(sender), sender["name"], worker["name"], "newer ordinary",
        say.with_header(sender["name"], "newer ordinary"), session_id=worker.get("session_id"))
    say._write_state(older, "pending", note="composer not empty")
    say._write_state(newer, "queued-busy", note="worker working; queued until idle",
                     queued_receiver=say._queued_identity(worker),
                     queued_sender=say._queued_identity(sender))

    def held_send(name, text, **kwargs):
        return host.SendResult(started=False, status="blocked", turn=None,
                               ended=False, reason="still blocked")

    fake.send_checked = held_send
    counts = say.retry_pending_for(fake, worker["name"])

    assert counts["delivered"] == 0
    assert say._read_record(newer)["state"] == "queued-busy"


def test_q3484_manual_pending_force_is_durable_for_later_delivery(fake, monkeypatch, tmp_path):
    worker = fake.members["dev-opencode"]
    monkeypatch.setattr(say, "_under_pressure", lambda name: True)
    assert say.say("opencode", "manually forced ordinary instruction") == 1
    record = _record_for(tmp_path, "manually forced ordinary instruction")
    assert record["forced"] is False

    worker["status"] = "working"
    fake.views[worker["name"]] = (Path(__file__).parent / "fixtures" / "q1858-opencode-busy.txt").read_text(
        encoding="utf-8")
    say.retry_pending(record_id=record["id"], force=True)
    queued = _record_for(tmp_path, "manually forced ordinary instruction")
    assert queued["state"] == "queued-busy"
    assert queued["forced"] is True

    worker["status"] = "idle"
    fake.views[worker["name"]] = _OPENCODE_EMPTY
    assert say.retry_pending_for(fake, worker["name"])["delivered"] == 1
    assert [name for name, _text in fake.sent] == [worker["name"]]


@pytest.mark.parametrize("state", ["queued-busy", "pending"])
@pytest.mark.parametrize("age_seconds", [10, 590, 600, 601])
def test_q3484_waiting_real_control_never_auto_transports_and_expires_at_ten_minutes(
        fake, tmp_path, state, age_seconds):
    sender = fake.members["dev-codex"]
    target = fake.members["dev-opencode"]
    target["status"] = "idle"
    fake.views[target["name"]] = _OPENCODE_EMPTY
    created = (datetime.datetime.now(datetime.timezone.utc)
               - datetime.timedelta(seconds=age_seconds)).isoformat()
    path = _q3484_control_record(tmp_path, sender, target, created_at=created)
    if state == "pending":
        say._write_state(path, "pending", note="composer not empty")

    counts = say.retry_pending_for(fake, target["name"])

    assert fake.sent == []
    assert fake.keys == []
    saved = say._read_record(path)
    if age_seconds < 600:
        assert counts["expired"] == 0
        assert saved["state"] == state
        assert "expiry_notice" not in saved
    else:
        assert counts["expired"] == 1
        assert saved["state"] == "expired"
        assert saved["expiry_notice"]["state"] == "needed"


def test_q3484_pending_retry_and_explicit_sweep_keep_a_young_waiting_control(fake, capsys, tmp_path):
    sender = fake.members["dev-codex"]
    target = fake.members["dev-opencode"]
    target["status"] = "idle"
    fake.views[target["name"]] = _OPENCODE_EMPTY
    created = (datetime.datetime.now(datetime.timezone.utc)
               - datetime.timedelta(seconds=10)).isoformat()
    path = _q3484_control_record(tmp_path, sender, target, created_at=created)
    say._write_state(path, "pending", note="composer not empty")

    assert say.retry_pending(record_id=path.stem) == 1
    assert fake.sent == []
    assert say._read_record(path)["state"] == "pending"
    assert "expiry_notice" not in say._read_record(path)
    capsys.readouterr()


def test_q3484_busy_claim_never_falls_through_and_expires_after_release(fake, tmp_path):
    sender = fake.members["dev-codex"]
    target = fake.members["dev-opencode"]
    target["status"] = "idle"
    fake.views[target["name"]] = _OPENCODE_EMPTY
    created = (datetime.datetime.now(datetime.timezone.utc)
               - datetime.timedelta(seconds=601)).isoformat()
    path = _q3484_control_record(tmp_path, sender, target, created_at=created)
    claim = say_outbox._claim_path(path)
    claim.parent.mkdir(parents=True, exist_ok=True)
    claim.write_text('{"pid": 123, "at": "synthetic"}', encoding="utf-8")

    first = say.retry_pending_for(fake, target["name"])
    assert first["expired"] == 0
    assert fake.sent == []
    assert say._read_record(path)["state"] == "queued-busy"

    claim.unlink()
    second = say.retry_pending_for(fake, target["name"])
    assert second["expired"] == 1
    assert fake.sent == []
    saved = say._read_record(path)
    assert saved["state"] == "expired"
    assert saved["expiry_notice"]["state"] == "needed"


def test_q3484_earlier_explicit_expiry_wins_for_a_waiting_control(fake, tmp_path):
    sender = fake.members["dev-codex"]
    target = fake.members["dev-opencode"]
    target["status"] = "idle"
    fake.views[target["name"]] = _OPENCODE_EMPTY
    now = datetime.datetime.now(datetime.timezone.utc)
    created = (now - datetime.timedelta(seconds=10)).isoformat()
    path = _q3484_control_record(tmp_path, sender, target, created_at=created)
    record = say._read_record(path)
    record["expires_at"] = (now - datetime.timedelta(seconds=1)).isoformat()
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")

    counts = say.retry_pending_for(fake, target["name"])

    assert counts["expired"] == 1
    assert fake.sent == []
    saved = say._read_record(path)
    assert saved["state"] == "expired"
    assert saved["expiry_notice"]["state"] == "needed"


def test_q3484_sweep_classifies_waiting_control_keep_then_expire_without_transport(fake, capsys, tmp_path):
    sender = fake.members["dev-codex"]
    target = fake.members["dev-opencode"]
    target["status"] = "idle"
    start = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=10)
    path = _q3484_control_record(tmp_path, sender, target, created_at=start.isoformat())
    root = tmp_path / ".hx" / "outbox"

    young = say_replay.dry_run_outbox(root, now=start + datetime.timedelta(seconds=10))
    old = say_replay.dry_run_outbox(root, now=start + datetime.timedelta(seconds=600))
    capsys.readouterr()

    assert young["keep"] == 1 and young["resend"] == 0 and young["expire"] == 0
    assert old["expire"] == 1 and old["resend"] == 0
    assert fake.sent == []
    assert say._read_record(path)["state"] == "queued-busy"


def test_q3484_drain_expires_an_old_waiting_control_without_transport(v1_steering, monkeypatch, tmp_path):
    hc, record = _hold_cloud2_now(
        v1_steering, monkeypatch, tmp_path, "Control: stop Q-3484", topic="course", control=True)
    path = say._outbox_dir(record["sender_key"]) / (record["id"] + ".json")
    saved = say._read_record(path)
    old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=601)).isoformat()
    saved.update({"created_at": old, "queued_at": old, "waiting_since": old})
    path.write_text(json.dumps(saved, indent=2) + "\n", encoding="utf-8")
    _cloud2_ready(hc)

    _watch_round()

    assert hc.sent == []
    expired = say._read_record(path)
    assert expired["state"] == "expired"
    assert expired["expiry_notice"]["state"] == "needed"


_Q3484_ERROR_EMPTY = (
    "ⓘ This content can’t be shown\n"
    "  Previous request ended in error.\n\n"
    "› Ask Codex to do anything\n\n"
    "  GPT-6.2 Sol medium · ~\\Documents\\Projects\\herdr-orchestration · Brief worker\n"
    "  ← for agents · ? for shortcuts                  ⚠ 1 warning · f2 to view\n"
)


def _q3484_error_route(v1_steering, monkeypatch, target, sender):
    hc = v1_steering
    member = hc.members[target]
    member.update(kind="codex", status="error", session_id="sid-error", session_reason=None, pid=4242, created_ms=123456)
    hc.views[target] = _Q3484_ERROR_EMPTY
    monkeypatch.setattr(hc, "own", lambda: hc.members[sender])
    return hc, member


def _q3484_accept_echo(hc, target, sender):
    sender_member = hc.members[sender]

    def accept(name):
        text = hc.sent[-1][1]
        hc.views[name] = (f'› <hc from="{sender_member["address"]}">{text}</hc>\n\n'
                          + _Q3484_ERROR_EMPTY)
        hc.members[name].update(status="working", turn=hc.members[name]["turn"] + 1)

    hc.on_send = accept


def test_q3484_error_codex_lead_accepts_one_ordinary_message(v1_steering, monkeypatch, capsys):
    v1_steering.members["dev-sol-orch"] = _member("dev-sol-orch", status="working", address="t8m")
    hc, _receiver = _q3484_error_route(v1_steering, monkeypatch, "dev-lead", "dev-sol-orch")
    _q3484_accept_echo(hc, "dev-lead", "dev-sol-orch")

    assert say.say("lead", "ordinary lead note") == 0
    assert len(hc.sent) == 1
    assert hc.keys == []
    assert "unreadable" not in capsys.readouterr().out


def test_q3484_error_codex_worker_accepts_one_ordinary_message(v1_steering, monkeypatch, capsys):
    hc, _receiver = _q3484_error_route(v1_steering, monkeypatch, "dev-sol2", "dev-lead")
    _q3484_accept_echo(hc, "dev-sol2", "dev-lead")

    assert say.say("sol2", "ordinary worker note") == 0
    assert len(hc.sent) == 1
    assert hc.keys == []
    assert "unreadable" not in capsys.readouterr().out



def test_q3484_error_codex_exact_staged_input_gets_one_enter(v1_steering, monkeypatch):
    v1_steering.members["dev-sol-orch"] = _member("dev-sol-orch", status="working", address="t8m")
    hc, receiver = _q3484_error_route(v1_steering, monkeypatch, "dev-lead", "dev-sol-orch")
    sender = hc.members["dev-sol-orch"]

    def stage(name):
        text = hc.sent[-1][1]
        draft = f'<hc from="{sender["address"]}">{text}</hc>\n'
        hc.views[name] = _Q3484_ERROR_EMPTY.replace("› Ask Codex to do anything", f"› {draft}")

    def press(member, *keys):
        hc.keys.append(["keys", member["address"], *keys])
        text = hc.sent[-1][1]
        hc.views[member["name"]] = (f'› <hc from="{sender["address"]}">{text}</hc>\n\n'
                                    + _Q3484_ERROR_EMPTY)
        member.update(status="working", turn=member["turn"] + 1)
        return True

    def run(*args, timeout=None):
        if args and args[0] == "keys":
            press(hc.members["dev-lead"], *args[2:])
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(args)

    hc.on_send = stage
    monkeypatch.setattr(hc, "_run", run)
    monkeypatch.setattr(hc, "read_address", lambda address, lines: hc.read("dev-lead", lines))
    monkeypatch.setattr(hc, "_member_at", lambda address: hc.members["dev-lead"].copy())

    assert say.say("lead", "ordinary lead note") == 0
    assert len(hc.sent) == 1
    assert hc.keys == [["keys", receiver["address"], "enter"]]


@pytest.mark.parametrize("label,status,view,expected", [
    ("unknown", "unknown", _Q3484_ERROR_EMPTY, "unreadable"),
    ("draft", "error", _Q3484_ERROR_EMPTY.replace("Ask Codex to do anything", "existing draft"), "composer not empty"),
    ("scrolled", "error", _Q3484_ERROR_EMPTY + "  esc latest\n", "scrolled up"),
    ("unproven", "error", "Previous request ended in error.\n", "no composer identified"),
])
def test_q3484_error_codex_negative_composer_states_hold(
        v1_steering, monkeypatch, capsys, label, status, view, expected):
    hc, _receiver = _q3484_error_route(v1_steering, monkeypatch, "dev-sol2", "dev-lead")
    hc.members["dev-sol2"]["status"] = status
    hc.views["dev-sol2"] = view

    assert say.say("sol2", "ordinary worker note") == 1
    assert expected in capsys.readouterr().out
    assert hc.sent == []
    assert hc.keys == []


def test_q3484_error_codex_incomplete_read_is_uncertain_without_transport(v1_steering, monkeypatch, capsys):
    hc, _receiver = _q3484_error_route(v1_steering, monkeypatch, "dev-sol2", "dev-lead")
    hc.views["dev-sol2"] = host.ReadText(_Q3484_ERROR_EMPTY, complete=False, how="screen")

    assert say.say("sol2", "ordinary worker note") == 1
    assert "composer read incomplete" in capsys.readouterr().out
    assert hc.sent == []
    assert hc.keys == []


def test_q3484_error_codex_changed_process_gets_no_enter(v1_steering, monkeypatch):
    v1_steering.members["dev-sol-orch"] = _member("dev-sol-orch", status="working", address="t8m")
    hc, _receiver = _q3484_error_route(v1_steering, monkeypatch, "dev-lead", "dev-sol-orch")

    def restart(name):
        _q3484_accept_echo(hc, name, "dev-sol-orch")
        hc.members[name]["pid"] += 1

    hc.on_send = restart
    monkeypatch.setattr(hc, "read_address", lambda address, lines: hc.read("dev-lead", lines))
    monkeypatch.setattr(hc, "_member_at", lambda address: hc.members["dev-lead"].copy())

    assert say.say("lead", "ordinary lead note") == 1
    assert len(hc.sent) == 1
    assert hc.keys == []


def test_q3484_error_codex_failed_transport_reports_reason_and_manual_next_step(
        v1_steering, monkeypatch, capsys):
    hc, _receiver = _q3484_error_route(v1_steering, monkeypatch, "dev-sol2", "dev-lead")
    hc.attempt_error = host.SendNotAttempted("hc not found")

    assert say.say("sol2", "ordinary worker note") == 1
    out = capsys.readouterr().out
    assert "hc not found" in out
    assert "hx say --pending" in out
    assert hc.sent == []


def test_q3484_error_codex_uncertain_send_is_not_retried_automatically(v1_steering, monkeypatch):
    v1_steering.members["dev-sol-orch"] = _member("dev-sol-orch", status="working", address="t8m")
    hc, _receiver = _q3484_error_route(v1_steering, monkeypatch, "dev-lead", "dev-sol-orch")
    sender = hc.members["dev-sol-orch"]
    monkeypatch.setattr(host, "CODEX_ENTER_DEADLINE", 0.01)
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)

    def stage(name):
        text = hc.sent[-1][1]
        draft = f'<hc from="{sender["address"]}">{text}</hc>\n'
        hc.views[name] = _Q3484_ERROR_EMPTY.replace("› Ask Codex to do anything", f"› {draft}")

    def run(*args, timeout=None):
        if args and args[0] == "keys":
            hc.keys.append(["keys", args[1], *args[2:]])
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(args)

    hc.on_send = stage
    monkeypatch.setattr(hc, "_run", run)
    monkeypatch.setattr(hc, "read_address", lambda address, lines: hc.read("dev-lead", lines))
    monkeypatch.setattr(hc, "_member_at", lambda address: hc.members["dev-lead"].copy())

    assert say.say("lead", "ordinary lead note") == 1
    assert len(hc.sent) == 1
    assert len(hc.keys) == 1
    sent = len(hc.sent)
    keys = len(hc.keys)
    say.retry_pending()
    assert len(hc.sent) == sent
    assert len(hc.keys) == keys


def test_q3484_explicit_steering_still_holds_on_error_status(v1_steering, monkeypatch, capsys):
    v1_steering.members["dev-sol-orch"] = _member("dev-sol-orch", status="working", address="t8m")
    hc, _receiver = _q3484_error_route(v1_steering, monkeypatch, "dev-sol2", "dev-sol-orch")

    assert say.say("sol2", "Stop now.", now=True, control=True) == 1
    assert "unreadable" in capsys.readouterr().out
    assert hc.sent == []
    assert hc.keys == []


def _q3484_uncertain_record(tmp_path: Path) -> dict:
    records = list((tmp_path / ".hx" / "outbox").rglob("*.json"))
    assert len(records) == 1
    return json.loads(records[0].read_text(encoding="utf-8"))


def _assert_q3484_ambiguous_oserror_diagnostic(
        v1_steering, monkeypatch, tmp_path: Path, capsys, target: str, sender: str) -> None:
    hc, _receiver = _q3484_error_route(v1_steering, monkeypatch, target, sender)
    hc.attempt_error = OSError("ambiguous pipe")
    from hx.__main__ import main

    assert main(["say", target.rsplit("-", 1)[-1], "ordinary", "error", "note"]) == 1
    captured = capsys.readouterr()
    assert captured.err == ""
    lines = captured.out.splitlines()
    assert len(lines) == 1
    line = lines[0]
    assert re.search(r"\b[0-9a-f]{32}\b", line)
    assert "uncertain" in line
    assert "ambiguous pipe" in line
    assert "do not retry" in line
    assert "receiver history" in line
    assert "hx say --pending --list" in line
    assert not re.search(r"hx say --pending (?!--list\b)", line)

    record = _q3484_uncertain_record(tmp_path)
    assert record["state"] == "uncertain"
    assert record["delivered"] is False
    assert "ambiguous pipe" in str(record.get("note"))
    capsys.readouterr()
    assert say.retry_pending() == 1
    assert say.retry_pending() == 1
    assert len(hc.sent) == 0
    assert len(hc.keys) == 0
    record = _q3484_uncertain_record(tmp_path)
    assert record["state"] == "uncertain"
    assert record["delivered"] is False


def test_q3484_error_codex_lead_ambiguous_transport_has_one_safe_cli_diagnostic(
        v1_steering, monkeypatch, tmp_path, capsys):
    v1_steering.members["dev-sol-orch"] = _member("dev-sol-orch", status="working", address="t8m")
    _assert_q3484_ambiguous_oserror_diagnostic(
        v1_steering, monkeypatch, tmp_path, capsys, "dev-lead", "dev-sol-orch")


def test_q3484_error_codex_worker_ambiguous_transport_has_one_safe_cli_diagnostic(
        v1_steering, monkeypatch, tmp_path, capsys):
    _assert_q3484_ambiguous_oserror_diagnostic(
        v1_steering, monkeypatch, tmp_path, capsys, "dev-sol2", "dev-lead")


def _q3484_bound_error_route(v1_steering, monkeypatch, tmp_path: Path, target: str, sender: str):
    hc, member = _q3484_error_route(v1_steering, monkeypatch, target, sender)
    sid = "11111111-2222-4333-8444-555555555555"
    member.update(session_id=sid, session_reason="v2 binding", pid=5150, created_ms=123456)
    root = tmp_path / "codex-sessions"
    log = root / "rollout-11111111-2222-4333-8444-555555555555.jsonl"
    log.parent.mkdir(parents=True)
    row = {
        "type": "session_meta",
        "timestamp": "2026-12-30T14:44:00+00:00",
        "payload": {"id": sid},
    }
    log.write_text(json.dumps(row) + "\n", encoding="utf-8")
    monkeypatch.setattr(say.say_proof.usage, "default_codex_sessions_dir", lambda: root)
    return hc, member, sid, log


def _q3484_only_record_path(tmp_path: Path) -> Path:
    records = list((tmp_path / ".hx" / "outbox").rglob("*.json"))
    assert len(records) == 1
    return records[0]


def _assert_q3484_bound_proof(record: dict, member: dict, sid: str) -> None:
    proof = record.get("proof")
    assert isinstance(proof, dict)
    assert isinstance(proof.get("cursor"), dict)
    assert proof["recipient"]["session_id"] == sid
    assert proof["recipient"]["pid"] == member["pid"] > 0
    assert proof["recipient"]["created_ms"] == member["created_ms"] > 0
    assert proof["recipient"]["address"] == member["address"]


@pytest.mark.parametrize("target,sender", [
    ("dev-lead", "dev-sol-orch"),
    ("dev-sol2", "dev-lead"),
])
def test_q3484_bound_error_codex_ambiguous_transport_keeps_proof_and_gives_safe_cli_diagnostic(
        v1_steering, monkeypatch, tmp_path, capsys, target, sender):
    if sender == "dev-sol-orch":
        v1_steering.members["dev-sol-orch"] = _member("dev-sol-orch", status="working", address="t8m")
    hc, member, sid, _log = _q3484_bound_error_route(
        v1_steering, monkeypatch, tmp_path, target, sender)
    checked = []

    def fail_transport(name, text, **kwargs):
        path = _q3484_only_record_path(tmp_path)
        record = json.loads(path.read_text(encoding="utf-8"))
        _assert_q3484_bound_proof(record, member, sid)
        checked.append(path.stem)
        raise OSError("ambiguous bound pipe")

    monkeypatch.setattr(hc, "send_checked", fail_transport)
    from hx.__main__ import main

    assert main(["say", target.rsplit("-", 1)[-1], "ordinary", "bound", "note"]) == 1
    captured = capsys.readouterr()
    assert captured.err == ""
    lines = captured.out.splitlines()
    assert len(lines) == 1
    line = lines[0]
    assert checked and checked[0] in line
    assert "ambiguous bound pipe" in line
    assert "uncertain" in line
    assert "do not retry" in line
    assert "receiver history" in line
    assert "hx say --pending --list" in line
    assert not re.search(r"hx say --pending (?!--list\b)", line)
    record = json.loads(_q3484_only_record_path(tmp_path).read_text(encoding="utf-8"))
    assert record["state"] == "uncertain"
    assert record["delivered"] is False
    _assert_q3484_bound_proof(record, member, sid)

    assert say.retry_pending() == 1
    assert say.retry_pending() == 1
    assert len(hc.sent) == 0
    assert len(hc.keys) == 0
    record = json.loads(_q3484_only_record_path(tmp_path).read_text(encoding="utf-8"))
    assert record["state"] == "uncertain"
    assert record["delivered"] is False
    assert len(checked) == 1


@pytest.mark.parametrize("target,sender", [
    ("dev-lead", "dev-sol-orch"),
    ("dev-sol2", "dev-lead"),
])
def test_q3484_bound_error_codex_exact_successful_proof(
        v1_steering, monkeypatch, tmp_path, target, sender):
    if sender == "dev-sol-orch":
        v1_steering.members["dev-sol-orch"] = _member("dev-sol-orch", status="working", address="t8m")
    hc, member, sid, log = _q3484_bound_error_route(
        v1_steering, monkeypatch, tmp_path, target, sender)
    sender_member = hc.members[sender]
    original_send = hc.send_checked
    checked = []

    def send_with_proof_check(name, text, **kwargs):
        record = json.loads(_q3484_only_record_path(tmp_path).read_text(encoding="utf-8"))
        _assert_q3484_bound_proof(record, member, sid)
        checked.append(record["id"])
        return original_send(name, text, **kwargs)

    def append_receipt(name):
        text = hc.sent[-1][1]
        envelope = f'<hc from="{sender_member["address"]}">{text}</hc>'
        row = {
            "type": "event_msg",
            "timestamp": "2026-12-30T14:44:01+00:00",
            "payload": {"type": "user_message", "message": envelope},
        }
        with log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")

    monkeypatch.setattr(hc, "send_checked", send_with_proof_check)
    hc.on_send = append_receipt

    assert say.say(target.rsplit("-", 1)[-1], "ordinary bound note") == 0
    assert len(checked) == 1
    assert len(hc.sent) == 1
    assert hc.keys == []
    record = json.loads(_q3484_only_record_path(tmp_path).read_text(encoding="utf-8"))
    assert record["state"] == "delivered"
    assert record["delivered"] is True
    _assert_q3484_bound_proof(record, member, sid)


@pytest.mark.parametrize("target,sender", [
    ("dev-lead", "dev-sol-orch"),
    ("dev-sol2", "dev-lead"),
])
def test_q3484_bound_error_codex_proven_no_send_keeps_manual_pending_path(
        v1_steering, monkeypatch, tmp_path, capsys, target, sender):
    if sender == "dev-sol-orch":
        v1_steering.members["dev-sol-orch"] = _member("dev-sol-orch", status="working", address="t8m")
    hc, member, sid, _log = _q3484_bound_error_route(
        v1_steering, monkeypatch, tmp_path, target, sender)
    hc.attempt_error = host.SendNotAttempted("hc not found")

    assert say.say(target.rsplit("-", 1)[-1], "ordinary bound note") == 1
    out = capsys.readouterr().out
    record_id = _q3484_only_record_path(tmp_path).stem
    assert record_id in out
    assert "hc not found" in out
    assert f"hx say --pending {record_id}" in out
    assert hc.sent == []
    assert hc.keys == []
    record = json.loads(_q3484_only_record_path(tmp_path).read_text(encoding="utf-8"))
    assert record["state"] == "pending"
    assert record["delivered"] is False
    _assert_q3484_bound_proof(record, member, sid)
