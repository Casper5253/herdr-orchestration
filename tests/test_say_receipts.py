from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from hx import briefs, devin, host, ledger, say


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


def test_delayed_wrapped_codex_paste_is_not_receipted_before_tab(fake, capsys):
    fake.members["dev-lead"].update(kind="codex", status="working")
    fake.advance = False
    wrapped = (_Q572 / "codex-wrapped.txt").read_text(encoding="utf-8")
    wrapped = wrapped.rsplit("\n", 2)[0] + "\n  tab to queue message\n"
    views = iter([_CODEX_IDLE_EMPTY, _CODEX_IDLE_EMPTY, wrapped, _CODEX_BUSY_QUEUED])
    fake.read = lambda *args: next(views)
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
    team = name.rsplit("-", 1)[0]
    return host.Member(
        name=name, team=team, role=role or name.rsplit("-", 1)[-1],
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
        return self.views.get(name, empty.get(self.members[name]["kind"], "some output\n>"))

    def press(self, member, *keys):
        self.keys.append(["keys", member["address"], *keys])
        member["turn"] += 1
        self.views["dev-lead"] = "submitted\n>"
        return True


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path):
    monkeypatch.setattr(say, "SUBMIT_POLL_SECONDS", 0.03)
    monkeypatch.setattr(say, "KEY_SETTLE_SECONDS", 0.005)
    monkeypatch.setattr(say, "RESUBMIT_WAIT_SECONDS", 0.03)
    monkeypatch.setattr(say, "POLL_INTERVAL_SECONDS", 0.002)
    # The resubmit wait is read from policy.json, whose 15s value overrides the
    monkeypatch.setattr(say, "_resubmit_wait_seconds", lambda policy: 0.03)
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
    brief = _arm_brief(tmp_path, "Arm: astra")

    with pytest.raises(briefs.BriefError) as exc:
        _send_as_lead(fake, "codex", brief)

    message = str(exc.value)
    assert "expected worker astra" in message
    assert "actual receiver codex" in message
    assert "send this brief to astra" in message
    assert fake.sent == []


def test_the_same_arm_brief_passes_to_the_named_worker(fake, capsys, tmp_path):
    brief = _arm_brief(tmp_path, "Arm: astra")
    fake.members["dev-astra"] = _member("dev-astra", kind="codex", address="t55")

    assert _send_as_lead(fake, "astra", brief) == 0

    assert fake.sent and fake.sent[0][0] == "dev-astra"


def test_force_still_bypasses_arm_validation_as_before(fake, capsys, tmp_path):
    brief = _arm_brief(tmp_path, "Arm: astra")
    fake.own = lambda: fake.members["dev-lead"]

    assert say.say("codex", f"New brief: read {brief} and do exactly that.", force=True) == 0

    assert fake.sent and fake.sent[0][0] == "dev-codex"


def test_a_brief_without_an_arm_line_is_unaffected(fake, capsys, tmp_path):
    brief = _arm_brief(tmp_path)
    fake.members["dev-opencode"]["cwd"] = str(tmp_path)

    assert _send_as_lead(fake, "opencode", brief) == 0

    assert fake.sent and fake.sent[0][0] == "dev-opencode"


def test_an_observed_model_mismatch_is_refused_with_the_fix(fake, capsys, tmp_path, monkeypatch):
    brief = _arm_brief(tmp_path, "Arm: astra gpt-6.3-astra")
    fake.members["dev-astra"] = _member("dev-astra", kind="codex", address="t55")
    fake.members["dev-astra"]["session_id"] = "sid-astra"
    monkeypatch.setattr(
        say.context,
        "_codex_applied_model",
        lambda sid, sessions_dir=None: {"model": "gpt-6.2-sol", "source": "test rollout"}
        if sid == "sid-astra" else None,
    )

    with pytest.raises(briefs.BriefError) as exc:
        _send_as_lead(fake, "astra", brief)

    message = str(exc.value)
    assert "expected model gpt-6.3-astra" in message
    assert "actual model gpt-6.2-sol" in message
    assert "change the Arm line" in message
    assert fake.sent == []


def test_a_codex_footer_model_mismatch_is_refused(fake, capsys, tmp_path):
    brief = _arm_brief(tmp_path, "Arm: astra gpt-6.3-astra")
    fake.members["dev-astra"] = _member("dev-astra", kind="codex", address="t55")

    with pytest.raises(briefs.BriefError) as exc:
        _send_as_lead(fake, "astra", brief)

    message = str(exc.value)
    assert "expected model gpt-6.3-astra" in message
    assert "actual model gpt-5.2-codex" in message
    assert fake.sent == []


def test_an_unobservable_model_is_not_checked_and_does_not_block_a_matching_worker(fake, capsys, tmp_path):
    brief = _arm_brief(tmp_path, "Arm: astra gpt-6.3-astra")
    fake.members["dev-astra"] = _member("dev-astra", kind="codex", address="t55")
    fake.views["dev-astra"] = "output\n› \n  91% context left\n"

    assert _send_as_lead(fake, "astra", brief) == 0

    captured = capsys.readouterr()
    assert "model was not checked" in captured.err
    assert fake.sent and fake.sent[0][0] == "dev-astra"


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
def test_devin_history_read_is_composer_evidence(fake, capsys, fixture):
    """Q-616, 18 Nov: an idle Devin pane reads how=history, complete=False
    (scrollback outgrew the buffer); that was refused as no composer and the
    send never ran. A history read ends at the same live screen, so its
    composer anchors count."""
    fake.members["dev-lead"]["kind"] = "devin"
    fake.views["dev-lead"] = host.ReadText(
        fixture, complete=False, why="printed", how="history")
    assert say.say("lead", "brief ends here") == 0
    assert capsys.readouterr().out.endswith("submitted\n")
    assert len(fake.sent) == 1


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


def test_live_screen_read_of_a_working_codex_is_composer_evidence(fake, capsys):
    """hc answers complete=False, how=screen, why=working for a live Codex pane (16 Nov)."""
    fake.members["dev-lead"]["kind"] = "codex"
    fake.views["dev-lead"] = host.ReadText(
        _CODEX_IDLE_EMPTY, complete=False, why="working", how="screen")
    fake.on_send = lambda name: fake.views.update({name: host.ReadText(
        _CODEX_IDLE_EMPTY, complete=False, why="working", how="screen")})
    assert say.say("lead", "brief ends here") == 0
    assert "submitted" in capsys.readouterr().out
    assert len(fake.sent) == 1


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
    monkeypatch.setattr(say, "_submission_evidence", _uncertain)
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
    monkeypatch.setattr(say, "_submission_evidence", _uncertain)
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
    monkeypatch.setattr(say, "_submission_evidence", _uncertain)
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
    monkeypatch.setattr(say, "_submission_evidence", _uncertain)
    assert say.say("lead", "brief ends here") == 1
    assert " -> t24: uncertain" in capsys.readouterr().out
    assert fake.keys == []


def test_uncertain_send_to_a_working_target_gets_no_key(fake, capsys, monkeypatch):
    fake.members["dev-lead"].update(kind="codex", status="working")
    fake.advance = False
    monkeypatch.setattr(say, "_submission_evidence", _uncertain)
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


def test_forced_message_to_a_working_worker_is_typed(fake, capsys, tmp_path):
    fake.members["dev-opencode"]["status"] = "working"

    assert say.say("opencode", "stop now", force=True) == 0
    assert len(fake.sent) == 1
    assert _record_for(tmp_path, "stop now")["state"] == "delivered"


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


def test_team_watch_drains_the_real_q1914_queued_busy_replay(fake, capsys, tmp_path):
    """The watcher drains an actual queued-busy outbox record on the ready edge."""
    from hx import team_watch

    fake.own = lambda: fake.members["dev-lead"]
    worker = fake.members["dev-opencode"]
    worker["status"] = "working"
    assert say.say("opencode", "brief ends here") == 0
    assert fake.sent == []
    assert _record_for(tmp_path)["state"] == "queued-busy"

    class KeepController:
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

    rc = team_watch.watch(
        "dev", interval=1.0, timeout=30, detected=fake,
        controller=KeepController(), emit=lambda line: None,
        sleep=sleep, clock=lambda: clock[0])

    assert rc == 0
    assert len(fake.sent) == 1
    assert _record_for(tmp_path)["state"] == "delivered"


def _cross_repo_brief(tmp_path: Path, worktree_line: str = "") -> tuple[Path, Path]:
    pane_repo = tmp_path / "herdr-orchestration"
    sg_repo = tmp_path / "sg-rain"
    brief = sg_repo / ".hx" / "briefs" / "Q-1800-perf.md"
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text(
        "Jotarium: Q-1816\n"
        "Outside check: replay passes.\n"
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
        with pytest.raises(ValueError, match="requires the verified team lead"):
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
    monkeypatch.setattr(say, "_flush_queued_busy_for",
                        lambda *args: pytest.fail("urgent delivery should not drain old work first"))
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
    monkeypatch.setattr(say, "_policy", lambda: policy)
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
    child.update(session_id="cloud-session", devin_resume_fingerprint="cloud-resume")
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
    assert check["child_session_id"] == "cloud-session"
    assert check["child_resume_fingerprint"] == "cloud-resume"
    assert check["child_slot"] == "DEVIN-CLOUD-01"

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
    elapsed = 60 if finished_on_first_poll else 62
    assert [(round(when - check["sent_at"]), target) for when, target, _ in alerts] == [(elapsed, parent["name"])]
    assert path.stem in alerts[0][2]
    assert len(hc.sent) == 1
    assert hc.keys == []


def test_the_ordinary_cloud_send_trigger_detaches_its_live_observer(monkeypatch, tmp_path):
    calls = []

    class Ready:
        def readline(self):
            return b"ready\n"

        def close(self):
            pass

    class Process:
        stdout = Ready()

        def kill(self):
            raise AssertionError("a verified observer must not be killed")

    def popen(argv, **kwargs):
        calls.append((argv, kwargs))
        return Process()

    monkeypatch.setattr(say.handoff_check.spawn, "Popen", popen)
    say.handoff_check.launch(tmp_path / "report.json", {"sender": "dev-sol2"})

    argv, kwargs = calls[0]
    assert "handoff_check" in argv[4]
    if os.name == "posix":
        assert kwargs["start_new_session"] is True
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["stdout"] is subprocess.PIPE


def _cloud_handoff_check(path: Path, child, parent, *, sent_at=100.0):
    child["created_ms"] = 11
    child["session_id"] = "cloud-session"
    child["devin_resume_fingerprint"] = hashlib.sha256(b"cloud-session").hexdigest()
    parent["created_ms"] = 22
    return {
        "parent_at_dispatch": {
            "address": parent["address"], "created_ms": parent["created_ms"],
            "turn": parent["turn"], "status": parent["status"],
        },
        "child": child["name"], "child_address": child["address"],
        "child_created_ms": child["created_ms"], "child_turn": child["turn"],
        "child_session_id": child["session_id"],
        "child_resume_fingerprint": child["devin_resume_fingerprint"],
        "child_slot": "DEVIN-CLOUD-01",
        "sender": child["name"], "recipient": parent["name"],
        "sent_at": sent_at, "source": "cloud finish", "flag_to": "lead",
    }


def test_cloud_unchanged_thinking_disconnect_wakes_the_current_owner_once(v1_steering, tmp_path):
    hc = v1_steering
    child = hc.members["dev-cloud2"]
    parent = hc.members["dev-sol2"]
    child.update(status="working", turn=5)
    parent.update(status="working", turn=4)
    path = tmp_path / "report-disconnect.json"
    path.write_text("{}", encoding="utf-8")
    check = _cloud_handoff_check(path, child, parent)
    hc.views[child["name"]] = (
        "Thinking\n"
        "⬝⬝⬝⬝■■■■  esc interrupt  12s\n"
        "websocket connection closed by server\n"
    )
    now = check["sent_at"]
    alerts = []

    def sleep(seconds):
        nonlocal now
        now += seconds
        hc.views[child["name"]] = (
            "Thinking\n"
            "■■⬝⬝⬝⬝■■  esc interrupt  13s\n"
            "websocket connection closed by server\n"
        )

    def notify(target, message, claim_enter):
        alerts.append((target, message))
        return "uncertain", "unknown delivery"

    say.handoff_check.observe_cloud_finish(
        path, check, detected=hc, clock=lambda: now, sleep=sleep, notify=notify)
    receipt = json.loads((tmp_path / "handoff-checks" / path.name).read_text(encoding="utf-8"))

    assert receipt["outcome"] == "failed"
    assert "closed by server" in receipt["reason"]
    assert len(alerts) == 1
    assert alerts[0][0] == parent["name"]
    assert "no new session" in alerts[0][1].lower() and "not resent" in alerts[0][1]
    assert receipt["notification"] == "uncertain"

    say.handoff_check.observe_cloud_finish(
        path, check, detected=hc, clock=lambda: now, sleep=sleep, notify=notify)
    assert len(alerts) == 1, "an uncertain owner wake must survive restart without replay"


def test_cloud_completion_during_reconnect_with_the_same_session_is_not_a_failure(
        v1_steering, tmp_path, monkeypatch):
    hc = v1_steering
    child = hc.members.pop("dev-cloud2")
    parent = hc.members["dev-sol2"]
    child.update(status="working", turn=5)
    parent.update(status="working", turn=4)
    path = tmp_path / "report-reconnect.json"
    path.write_text("{}", encoding="utf-8")
    check = _cloud_handoff_check(path, child, parent)
    registry = tmp_path / "workers.json"
    monkeypatch.setenv("HX_DEVIN_CLOUD_WORKERS", str(registry))
    now = check["sent_at"]
    polls = 0
    alerts = []

    def sleep(seconds):
        nonlocal now, polls
        now += seconds
        polls += 1
        if polls == 2:
            reattached = dict(child)
            reattached.update(address="t94", created_ms=99,
                              status="idle", turn=check["child_turn"] + 1)
            hc.members["dev-cloud2"] = reattached
            parent["turn"] += 1
        if polls == 3:
            registry.write_text(json.dumps({"slots": [{
                "slot": "DEVIN-CLOUD-01", "status": "attached",
                "billing_mode": "Free", "session_id": "cloud-session",
                "holder_name": "dev-cloud2", "holder_terminal": "t94",
            }]}), encoding="utf-8")

    say.handoff_check.observe_cloud_finish(
        path, check, detected=hc, clock=lambda: now, sleep=sleep,
        notify=lambda target, message, claim_enter: alerts.append((target, message)))
    receipt = json.loads((tmp_path / "handoff-checks" / path.name).read_text(encoding="utf-8"))

    assert receipt["outcome"] == "started"
    assert alerts == []


def test_a_replaced_cloud_session_wakes_the_owner_once_without_recovery(
        v1_steering, tmp_path, monkeypatch):
    hc = v1_steering
    child = hc.members["dev-cloud2"]
    parent = hc.members["dev-sol2"]
    child.update(status="working", turn=5)
    parent.update(status="working", turn=4)
    path = tmp_path / "report-replaced.json"
    path.write_text("{}", encoding="utf-8")
    check = _cloud_handoff_check(path, child, parent)
    replacement = dict(child)
    replacement.update(address="t95", created_ms=95,
                       devin_resume_fingerprint=hashlib.sha256(b"replacement-session").hexdigest())
    hc.members["dev-cloud2"] = replacement
    registry = tmp_path / "workers.json"
    registry.write_text(json.dumps({"slots": [{
        "slot": "DEVIN-CLOUD-01", "status": "attached",
        "billing_mode": "Free", "session_id": "replacement-session",
        "holder_name": "dev-cloud2", "holder_terminal": "t95",
    }]}), encoding="utf-8")
    monkeypatch.setenv("HX_DEVIN_CLOUD_WORKERS", str(registry))
    now = check["sent_at"]
    alerts = []

    say.handoff_check.observe_cloud_finish(
        path, check, detected=hc, clock=lambda: now, sleep=lambda seconds: None,
        notify=lambda target, message, claim_enter: alerts.append((target, message)) or ("delivered", None))
    receipt = json.loads((tmp_path / "handoff-checks" / path.name).read_text(encoding="utf-8"))

    assert receipt["outcome"] == "failed"
    assert "session changed" in receipt["reason"]
    assert len(alerts) == 1 and alerts[0][0] == parent["name"]
    assert hc.sent == [] and hc.keys == []


def test_a_cloud_report_held_for_a_busy_owner_is_observed_until_their_next_turn(v1_steering, tmp_path):
    hc = v1_steering
    child = hc.members["dev-cloud2"]
    parent = hc.members["dev-sol2"]
    child.update(status="working", turn=5)
    parent.update(status="working", turn=4)
    path = tmp_path / "report-busy-owner.json"
    path.write_text("{}", encoding="utf-8")
    check = _cloud_handoff_check(path, child, parent)
    now = check["sent_at"]
    alerts = []

    def sleep(seconds):
        nonlocal now
        now += seconds
        if child["status"] == "working":
            child.update(status="idle", turn=check["child_turn"] + 1)
        elif now >= check["sent_at"] + 12:
            parent["turn"] += 1

    say.handoff_check.observe_cloud_finish(
        path, check, detected=hc, clock=lambda: now, sleep=sleep,
        notify=lambda target, message, claim_enter: alerts.append((target, message)))
    receipt = json.loads((tmp_path / "handoff-checks" / path.name).read_text(encoding="utf-8"))

    assert receipt["outcome"] == "started"
    assert alerts == []


def test_a_replaced_owner_terminal_still_gets_the_logical_owner_wake_once(v1_steering, tmp_path):
    hc = v1_steering
    child = hc.members["dev-cloud2"]
    parent = hc.members["dev-sol2"]
    child.update(status="working", turn=5)
    parent.update(status="working", turn=4)
    path = tmp_path / "report-owner-replaced.json"
    path.write_text("{}", encoding="utf-8")
    check = _cloud_handoff_check(path, child, parent)
    now = check["sent_at"]
    alerts = []

    def sleep(seconds):
        nonlocal now
        now += seconds
        if child["status"] == "working":
            child.update(status="idle", turn=check["child_turn"] + 1)
            parent["created_ms"] += 1

    say.handoff_check.observe_cloud_finish(
        path, check, detected=hc, clock=lambda: now, sleep=sleep,
        notify=lambda target, message, claim_enter: alerts.append((target, message)) or ("uncertain", "unknown"))
    receipt = json.loads((tmp_path / "handoff-checks" / path.name).read_text(encoding="utf-8"))

    assert receipt["outcome"] == "flagged"
    assert len(alerts) == 1 and alerts[0][0] == parent["name"]

    say.handoff_check.observe_cloud_finish(
        path, check, detected=hc, clock=lambda: now, sleep=sleep,
        notify=lambda target, message, claim_enter: alerts.append((target, message)) or ("uncertain", "unknown"))
    assert len(alerts) == 1


def test_a_cloud_turn_that_never_finishes_wakes_sol_at_the_bounded_deadline(v1_steering, tmp_path):
    hc = v1_steering
    child = hc.members["dev-cloud2"]
    parent = hc.members["dev-sol2"]
    child.update(status="working", turn=5)
    parent.update(status="working", turn=4)
    path = tmp_path / "report-deadline.json"
    path.write_text("{}", encoding="utf-8")
    check = _cloud_handoff_check(path, child, parent)
    now = check["sent_at"]
    alerts = []

    def sleep(seconds):
        nonlocal now
        now += say.handoff_check.CLOUD_WATCH_SECONDS

    say.handoff_check.observe_cloud_finish(
        path, check, detected=hc, clock=lambda: now, sleep=sleep,
        notify=lambda target, message, claim_enter: alerts.append((target, message)) or ("delivered", None))
    receipt = json.loads((tmp_path / "handoff-checks" / path.name).read_text(encoding="utf-8"))

    assert receipt["outcome"] == "failed"
    assert "bounded watch deadline" in receipt["reason"]
    assert len(alerts) == 1 and alerts[0][0] == parent["name"]


def test_two_consecutive_cloud_completions_each_get_one_bounded_owner_wake(v1_steering, tmp_path):
    hc = v1_steering
    child = hc.members["dev-cloud2"]
    parent = hc.members["dev-sol2"]
    child.update(status="working", turn=5)
    parent.update(status="working", turn=4)
    alerts = []

    def run_one(index, base_turn):
        path = tmp_path / f"report-{index}.json"
        path.write_text("{}", encoding="utf-8")
        check = _cloud_handoff_check(path, child, parent, sent_at=100.0 + index * 1000)
        check["child_turn"] = base_turn
        now = check["sent_at"]

        def sleep(seconds):
            nonlocal now
            now += seconds
            if child["status"] == "working":
                child.update(status="idle", turn=base_turn + 1)

        say.handoff_check.observe_cloud_finish(
            path, check, detected=hc, clock=lambda: now, sleep=sleep,
            notify=lambda target, message, claim_enter: alerts.append((path.stem, target)) or ("uncertain", "unknown"))
        child.update(status="working", turn=base_turn + 1)
        return path

    paths = [run_one(1, 5), run_one(2, 6)]
    assert sorted(alerts) == sorted([(path.stem, parent["name"]) for path in paths])
    for index, base_turn in ((1, 5), (2, 6)):
        path = tmp_path / f"report-{index}.json"
        check = _cloud_handoff_check(path, child, parent, sent_at=100.0 + index * 1000)
        check["child_turn"] = base_turn
        say.handoff_check.observe_cloud_finish(
            path, check, detected=hc, clock=lambda: 9999.0, sleep=lambda seconds: None,
            notify=lambda target, message, claim_enter: alerts.append((path.stem, target)) or ("uncertain", "unknown"))
    assert len(alerts) == 2, "restart after uncertain delivery must not replay either wake"


@pytest.mark.parametrize("scenario", ["exact", "sender-replaced", "foreign", "missing", "busy", "existing-draft"])
def test_detached_handoff_uses_verified_sender_then_real_notification_transport(
    monkeypatch, tmp_path, scenario,
):
    terminal_pid = os.getpid() + 100000
    terminals = {
        address: {"address": address, "pid": terminal_pid + i, "created_ms": 1, "state": "live",
                  "labels": {"team": "dev", "role": role}, "turn": 4,
                  "status": {"app": "codex", "state": "idle"}}
        for i, (address, role) in enumerate((("t80", "sol2"), ("t7z", "sol1"), ("t7y", "astra")))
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
                if member["name"] == "dev-astra":
                    member["session_id"] = "isolated-alert"
            return members

        def _run(self, *args, **kwargs):
            nonlocal screen, sent_draft
            if args[0] == "ls":
                data = {"terminals": [{"address": address} for address in terminals]}
            elif args[0] == "read":
                data = {"text": screen}
            else:
                calls.append(args)
                if args[0] == "send":
                    sender = "t81 dev-opencode" if scenario == "foreign" else "t80 dev-sol2"
                    sent_draft = f'\u203a <hc from="{sender}">{args[2]}</hc>'
                    if scenario != "missing":
                        screen = f"{sent_draft}\n\n{_CODEX_STATUS}"
                    if scenario == "busy":
                        terminals["t7y"]["status"]["state"] = "working"
                else:
                    assert args[:3] == ("keys", "t7y", "enter")
                    receipt = json.loads((tmp_path / "handoff-checks" / "report.json").read_text(encoding="utf-8"))
                    assert receipt["notification_enter_attempted"] is True
                    screen = f"{sent_draft}\n\n{_CODEX_IDLE_EMPTY}"
                data = {"turn": 4, "started": True, "status": "idle"}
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
             "sent_at": 100.0, "flag_to": "astra", "address": "t7z", "created_ms": 1, "turn": 4}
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
    elif scenario == "existing-draft":
        assert calls == []
        assert receipt["notification"] == "pending"
    else:
        assert calls[0][:2] == ("send", "t7y")
        assert "Idle hand-off report" in calls[0][2]
        if scenario == "exact":
            assert len(calls) == 2
            assert calls[1][:3] == ("keys", "t7y", "enter")
            assert receipt["notification"] == "delivered"
        else:
            assert len(calls) == 1
            assert "notification_enter_attempted" not in receipt
            assert receipt["notification"] == "uncertain"


@pytest.mark.parametrize("scenario", [
    "exact", "other-sender", "edit", "space-edit", "new-session", "new-turn", "busy",
    "popup", "no-session", "changed-on-recheck", "lost-press", "concurrent-replay",
])
def test_t80_kept_report_submits_only_its_exact_unchanged_idle_draft(
    v1_steering, monkeypatch, scenario,
):
    hc = v1_steering
    astra = _member("dev-astra", address="t7y")
    hc.members["dev-astra"] = astra
    monkeypatch.setattr(hc, "own", lambda: astra)
    recipient = hc.members["dev-sol2"]
    recipient.update(status="idle", session_id=None if scenario == "no-session" else "isolated-q1968", created_ms=42)
    checks = []
    monkeypatch.setattr(say.handoff_check, "launch", lambda path, check: checks.append(path))
    report = ("[team report from dev-astra] Q-1965 live 20bcb54. Q-1966 reviewed PASS and merged abbde10. "
              "Record the full seat RAM measurement once a normal v1 relaunch uses the new overrides, "
              "no forced restart. Keep Q-1965 live trial separate and ensure Q-1967 receipt handoff starts when Cloud1 is free.")
    middle = " RAM measurement"
    top, tail = report.split(middle, 1)
    draft = f'\u203a <hc from="t7y dev-astra">{top}\n  {middle.strip()}{tail}</hc>'
    reads = 0

    def on_send(name):
        nonlocal draft
        if scenario == "other-sender":
            draft = draft.replace("t7y dev-astra", "t81 dev-opencode")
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
            return view.replace("Cloud1", "Cloud2")
        return view

    def press(member, *keys):
        hc.keys.append(list(keys))
        if scenario == "concurrent-replay":
            ((path, current, _),) = say.records_for("dev__astra")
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
    (path,) = say._outbox_dir("dev__astra").glob("*.json")
    record = json.loads(path.read_text(encoding="utf-8"))
    assert checks == ([] if expected_success else [path])
    assert record["state"] == ("delivered" if expected_success else "accepted")
    assert hc.keys == ([["enter"]] if scenario in {"exact", "lost-press", "concurrent-replay"} else [])
    if scenario == "lost-press":
        assert record["idle_enter_attempted"] is True
        assert "could not be confirmed" in record["note"]


def test_new_v1_brief_stays_held_even_if_marked_control(v1_steering, monkeypatch, capsys):
    hc = v1_steering
    monkeypatch.setattr(say, "_validate_brief_for_receiver", lambda *args, **kwargs: None)
    assert say.say("sol2", "New brief: read .hx/briefs/example.md", control=True) == 0
    assert capsys.readouterr().out.endswith("queued-busy (worker working; queued until idle)\n")
    assert hc.sent == []


def test_v1_auto_supersession_cancels_only_held_followups_in_the_same_scope(v1_steering, capsys):
    hc = v1_steering
    sender = hc.members["dev-codex"]
    key = say._sender_key(sender)
    def held(body, *, target="dev-sol2", task=None, session_id=None):
        path = say._write_outbox(key, sender["name"], target, body, body, task_id=task, session_id=session_id)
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
    text = "[team from dev-codex] Updated timing"
    hc.on_send = lambda name: hc.views.update({
        name: f'\u203a <hc from="t9">{text}</hc>\n\n{_CODEX_IDLE_EMPTY}',
    })
    assert say.say("sol2", "Updated timing") == 0
    assert capsys.readouterr().out.endswith("steered\n")
    assert say._record_state(say._read_record(old)) == "cancelled"
    assert all(say._record_state(say._read_record(path)) == "queued-busy" for path in distinct)


def test_team_lead_can_steer_a_brief_to_busy_sol2(v1_steering, monkeypatch, capsys):
    hc = v1_steering
    monkeypatch.setattr(hc, "own", lambda: hc.members["dev-lead"])
    monkeypatch.setattr(say, "_validate_brief_for_receiver", lambda *args, **kwargs: None)
    brief = "New brief: read .hx/briefs/example.md"
    hc.on_send = lambda name: hc.views.update({
        name: f'\u203a <hc from="t24">[team from dev-lead] {brief}</hc>\n\n{_CODEX_IDLE_EMPTY}',
    })
    assert say.say("sol2", brief, now=True) == 0
    assert hc.checked == [{"if_status": "working"}]
    assert capsys.readouterr().out.endswith("steered\n")


def test_v1_brief_stays_held_if_receiver_starts_work_before_transport(v1_steering, monkeypatch, capsys):
    hc = v1_steering
    hc.members["dev-sol2"]["status"] = "idle"
    monkeypatch.setattr(say, "_host_status", lambda *args: "working")
    monkeypatch.setattr(say, "_validate_brief_for_receiver", lambda *args, **kwargs: None)
    assert say.say("sol2", "New brief: read .hx/briefs/example.md") == 0
    assert capsys.readouterr().out.endswith("queued-busy (worker working; queued until idle)\n")
    assert hc.sent == []
