"""Q-2017: OpenCode MaxListenersExceededWarning hides the composer; refuse before any key."""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import time
from pathlib import Path

import pytest

from hx import host, say, say_intent, say_receipts
from screen_helpers import screen_text


FIXTURE = Path(__file__).parent / "fixtures" / "q2017-opencode-maxlisteners.txt"
FIXTURE_BYTES = FIXTURE.read_bytes()
FIXTURE_TEXT = FIXTURE_BYTES.decode("utf-8")
FIXTURE_LINES = FIXTURE_TEXT.splitlines()
WARNING_BLOCK = "\n".join(FIXTURE_LINES[35:37])
Q1858_OPENCODE_IDLE = (Path(__file__).parent / "fixtures" / "q1858-opencode-idle.txt").read_text(
    encoding="utf-8")
OPENCODE_EMPTY = "\u2503  \nBuild \u00b7 opencode"
OPENCODE_DRAFT = "\u2503  my existing draft\nBuild \u00b7 opencode"
CODEX_IDLE_EMPTY = "\u203a \n\n  gpt-5.2-codex high \u00b7 91% context left"
OPENCODE_WARNING_KIND = "opencode-warning-hides-composer"


def _member(name, role=None, kind="codex", status="idle", address="t1", session_id=None):
    team = name.rsplit("-", 1)[0]
    return host.Member(
        name=name, team=team, role=role or name.rsplit("-", 1)[-1], kind=kind,
        status=status, cwd="C:\\repo", address=address,
        session_id=session_id or f"ses-{name.rsplit('-', 1)[-1]}",
        session_reason=None, focused=None, turn=4,
    )


class FakeHc:
    def __init__(self):
        self.members = {
            "dev-codex": _member("dev-codex", address="t9", session_id="ses-codex"),
            "dev-lead": _member("dev-lead", role="lead", kind="claude", address="t24", session_id="ses-lead"),
            "dev-opencode": _member("dev-opencode", kind="opencode", address="t13", session_id="ses-opencode"),
            "dev-devin": _member("dev-devin", kind="devin", address="t46", session_id="ses-devin"),
        }
        self.own_member = self.members["dev-codex"]
        self.sent = []
        self.keys = []
        self.views = {}
        self.read_sequence = []
        self.reads = 0
        self.on_send = None
        self.advance = True

    def own(self):
        return self.own_member

    def all_members(self):
        return list(self.members.values())

    def team(self, prefix):
        return {m["name"]: m for m in self.members.values() if m["name"].startswith(prefix)}

    def info(self, name):
        return self.members[name]

    def send(self, name, text):
        return 0

    def send_checked(self, name, text, **kwargs):
        self.sent.append((name, text))
        member = self.members[name]
        sent_turn = member["turn"]
        if self.advance:
            member["turn"] += 1
        if self.on_send:
            self.on_send(name)
        return host.SendResult(started=True, status=member["status"], turn=sent_turn,
                               ended=False, reason=None)

    def send_slash(self, member, command):
        return True

    def read(self, name, lines=200):
        self.reads += 1
        if self.read_sequence:
            value = self.read_sequence.pop(0)
            return screen_text(value() if callable(value) else value)
        if name in self.views:
            return screen_text(self.views[name])
        empty = {"codex": CODEX_IDLE_EMPTY, "opencode": OPENCODE_EMPTY,
                 "devin": "\u276d Guide Devin while it works\n" + "\u2500" * 20 + "\nSWE-2 High \u00b7 accept edits"}
        return screen_text(empty.get(self.members[name]["kind"], "some output\n>"))

    def press(self, member, *keys):
        self.keys.append(("*keys", member["address"], *keys))
        return True


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeHc:
    monkeypatch.setattr(say_receipts, "SUBMIT_POLL_SECONDS", 0.03)
    monkeypatch.setattr(say_receipts, "KEY_SETTLE_SECONDS", 0.005)
    monkeypatch.setattr(say_intent, "RESUBMIT_WAIT_SECONDS", 0.03)
    monkeypatch.setattr(say_receipts, "POLL_INTERVAL_SECONDS", 0.002)
    monkeypatch.setattr(say_intent, "_resubmit_wait_seconds", lambda policy: 0.03)
    monkeypatch.setattr(say, "_under_pressure", lambda name: False)
    monkeypatch.setattr(say, "_over_pace", lambda name, body: False)
    monkeypatch.setattr(say_intent, "_jotarium_status", lambda ref: None)
    hc = FakeHc()
    monkeypatch.setenv("HC_TERMINAL_ID", "t9")
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_LEDGER_PATH", str(tmp_path / ".hx" / "ledger.json"))
    monkeypatch.setenv("HX_LOCK_PATH", str(tmp_path / ".hx" / "ledger.lock"))
    monkeypatch.setattr(host, "detect", lambda: hc)
    return hc


def _records(tmp_path: Path) -> list[dict]:
    records = []
    for path in sorted((tmp_path / ".hx" / "outbox").rglob("*.json")):
        records.append(json.loads(path.read_text(encoding="utf-8")))
    return records


def _only_record(tmp_path: Path) -> dict:
    records = _records(tmp_path)
    assert len(records) == 1, records
    return records[0]


def _assert_no_transport(fake: FakeHc) -> None:
    assert fake.sent == []
    assert fake.keys == []


def _assert_warning_refusal(record: dict, *, task_id: str = "Q-2017") -> None:
    assert record["state"] == "failed"
    assert record["delivered"] is False
    assert record["delivered_at"] is None
    assert record["no_send"] is True
    assert record["refusal_kind"] == OPENCODE_WARNING_KIND
    note = str(record.get("note") or "")
    assert "refused" in note.lower()
    assert OPENCODE_WARNING_KIND in note
    assert "MaxListenersExceededWarning" in note
    assert "hides the composer" in note
    assert "recover" in note.lower()
    assert "Enter" in note and "Tab" in note and "force" in note
    assert "no message was sent" in note
    assert record["target"] == "dev-opencode"
    assert record["session_id"] == "ses-opencode"
    assert record["task_id"] == task_id
    assert record["history"]
    assert "cancelled" in [entry.get("state") for entry in record["history"]]


def _write_pending(tmp_path: Path, *, session_id: str = "ses-opencode",
                   task_id: str = "Q-2017", body: str = "held one-line message") -> str:
    message_id = "pendingq2017"
    directory = tmp_path / ".hx" / "outbox" / "dev__codex"
    directory.mkdir(parents=True, exist_ok=True)
    now = datetime.datetime.now(datetime.timezone.utc)
    record = {
        "id": message_id, "sender": "dev-codex", "sender_key": "dev__codex",
        "target": "dev-opencode", "body": body, "text": f"[team from dev-codex] {body}",
        "created_at": (now - datetime.timedelta(seconds=5)).isoformat(),
        "updated_at": (now - datetime.timedelta(seconds=5)).isoformat(),
        "state": "pending", "delivered": False, "delivered_at": None,
        "task_id": task_id, "session_id": session_id,
        "expires_at": (now + datetime.timedelta(hours=1)).isoformat(),
        "history": [{"state": "held", "at": (now - datetime.timedelta(seconds=5)).isoformat()}],
    }
    (directory / f"{message_id}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    return message_id


def test_saved_t8k_fixture_preserves_geometry_and_warning_location():
    lines = FIXTURE_TEXT.splitlines()
    warning_index = next(i for i, line in enumerate(lines)
                         if "MaxListenersExceededWarning" in line and "11 drain listeners added to [WriteStream]" in line)
    assert lines[warning_index].startswith("  \u2503  (node:33580) MaxListenersExceededWarning:")
    assert any(line.lstrip().startswith("\u2503") for line in lines[:warning_index])
    assert any(re.match(r"\s*\u2579\u2580+", line) for line in lines[warning_index + 1:])
    assert not any(line.lstrip().startswith("\u2503") for line in lines[warning_index + 1:])
    assert "Possible EventEmitter memory leak detected" in FIXTURE_TEXT
    assert "(Use `opencode.exe --trace-warnings ...` to show where the warning was created)" in FIXTURE_TEXT
    assert "Build \u00b7" in FIXTURE_TEXT
    assert FIXTURE_BYTES == FIXTURE.read_bytes()
    assert FIXTURE_BYTES.decode("utf-8") == FIXTURE_TEXT


def test_initial_send_with_warning_hiding_composer_refuses_before_transport(fake, tmp_path, capsys):
    fake.views["dev-opencode"] = FIXTURE_TEXT
    assert say.say("opencode", "probe message", task="Q-2017") == 1
    _assert_no_transport(fake)
    output = capsys.readouterr().out
    assert "refused" in output.lower()
    assert OPENCODE_WARNING_KIND in output
    assert "MaxListenersExceededWarning" in output
    assert "hides the composer" in output
    assert "recover" in output.lower()
    _assert_warning_refusal(_only_record(tmp_path))


@pytest.mark.parametrize("flags", [{"force": True}, {"control": True}])
def test_force_or_control_cannot_type_into_warning_hidden_composer(fake, tmp_path, capsys, flags):
    fake.views["dev-opencode"] = FIXTURE_TEXT
    assert say.say("opencode", "probe message", task="Q-2017", **flags) == 1
    _assert_no_transport(fake)
    output = capsys.readouterr().out
    assert "refused" in output.lower()
    assert OPENCODE_WARNING_KIND in output
    _assert_warning_refusal(_only_record(tmp_path))


def test_targeted_pending_replay_refuses_warning_without_retry_or_keys(fake, tmp_path, capsys):
    message_id = _write_pending(tmp_path)
    fake.views["dev-opencode"] = FIXTURE_TEXT
    assert say.retry_pending(record_id=message_id) == 1
    _assert_no_transport(fake)
    output = capsys.readouterr().out
    assert message_id in output
    assert OPENCODE_WARNING_KIND in output
    assert "hides the composer" in output
    record = _only_record(tmp_path)
    assert record["id"] == message_id
    _assert_warning_refusal(record)
    capsys.readouterr()
    assert say.retry_pending(record_id=message_id) == 1
    assert "Expected one pending record" in capsys.readouterr().out
    _assert_no_transport(fake)


def test_warning_on_final_pre_send_read_refuses_before_transport(fake, tmp_path, capsys):
    fake.read_sequence = [Q1858_OPENCODE_IDLE, FIXTURE_TEXT]
    assert say.say("opencode", "probe message", task="Q-2017") == 1
    _assert_no_transport(fake)
    assert fake.reads == 2
    output = capsys.readouterr().out
    assert "refused" in output.lower()
    assert OPENCODE_WARNING_KIND in output
    _assert_warning_refusal(_only_record(tmp_path))


def test_warning_without_composer_refuses_without_keys_or_transport(fake, tmp_path, capsys):
    fake.views["dev-opencode"] = "\n".join(WARNING_BLOCK.splitlines())
    assert say.say("opencode", "probe message", task="Q-2017") == 1
    _assert_no_transport(fake)
    output = capsys.readouterr().out
    assert "refused" in output.lower()
    assert OPENCODE_WARNING_KIND in output
    _assert_warning_refusal(_only_record(tmp_path))


def test_incomplete_frame_with_warning_refuses_without_transport(fake, tmp_path, capsys):
    fake.views["dev-opencode"] = host.ReadText(FIXTURE_TEXT, complete=False, why="truncated", how="tail")
    assert say.say("opencode", "probe message", task="Q-2017") == 1
    _assert_no_transport(fake)
    output = capsys.readouterr().out
    assert "refused" in output.lower()
    assert OPENCODE_WARNING_KIND in output
    _assert_warning_refusal(_only_record(tmp_path))


def _warning_outside(placement: str) -> str:
    lines = Q1858_OPENCODE_IDLE.splitlines()
    warning = WARNING_BLOCK.splitlines()
    if placement == "history":
        return "\n".join(warning + [""] + lines)
    index = next(i for i, line in enumerate(lines) if line.lstrip().startswith("\u2503"))
    return "\n".join(lines[:index] + warning + lines[index:])


@pytest.mark.parametrize("placement", ["history", "outside"])
def test_benign_warning_outside_intact_empty_composer_still_delivers(fake, tmp_path, capsys, placement):
    fake.views["dev-opencode"] = _warning_outside(placement)
    assert host.pane_state(fake.views["dev-opencode"], "opencode") == "idle"
    assert host._composer_empty(host._composer_text(fake.views["dev-opencode"], "opencode") or "", "opencode")
    assert say.say("opencode", "probe message", task="Q-2017") == 0
    assert len(fake.sent) == 1
    assert fake.keys == []
    assert "submitted" in capsys.readouterr().out
    assert _only_record(tmp_path)["state"] == "delivered"


@pytest.mark.parametrize("draft", [OPENCODE_DRAFT, OPENCODE_DRAFT.replace("draft", "edited draft")])
def test_benign_warning_outside_intact_nonempty_or_edited_draft_still_refuses(fake, tmp_path, capsys, draft):
    fake.views["dev-opencode"] = f"{WARNING_BLOCK}\n{draft}"
    assert say.say("opencode", "probe message", task="Q-2017") == 1
    _assert_no_transport(fake)
    output = capsys.readouterr().out
    assert "composer not empty" in output
    assert "MaxListenersExceededWarning" not in output
    record = _only_record(tmp_path)
    assert record["state"] == "pending"
    assert record["note"] == "composer not empty"


def test_other_provider_keeps_existing_warning_and_missing_composer_behavior(fake, tmp_path, capsys):
    fake.members["dev-lead"].update(kind="codex")
    fake.views["dev-lead"] = f"{WARNING_BLOCK}\n\n{CODEX_IDLE_EMPTY}"
    assert say.say("lead", "probe message", task="Q-2017") == 0
    assert len(fake.sent) == 1
    assert fake.keys == []
    capsys.readouterr()

    fake.views["dev-lead"] = "no composer visible\n" + WARNING_BLOCK
    assert say.say("lead", "second message", task="Q-2017") == 1
    assert fake.keys == []
    assert "uncertain (no composer identified)" in capsys.readouterr().out
    records = _records(tmp_path)
    second = next(record for record in records if record.get("body") == "second message")
    assert second["state"] == "uncertain"
    assert second["note"] == "no composer identified"


def test_generic_missing_composer_and_nonmatching_warning_keep_prior_behavior(fake, tmp_path, capsys):
    fake.views["dev-opencode"] = "no composer visible"
    assert say.say("opencode", "probe one", task="Q-2017") == 1
    _assert_no_transport(fake)
    assert "uncertain (no composer identified)" in capsys.readouterr().out

    fake.views["dev-opencode"] = "MaxListenersExceededWarning: unrelated warning\nno composer visible"
    assert say.say("opencode", "probe two", task="Q-2017") == 1
    _assert_no_transport(fake)
    output = capsys.readouterr().out
    assert "uncertain (no composer identified)" in output
    assert OPENCODE_WARNING_KIND not in output
    records = _records(tmp_path)
    for record in records:
        assert record["state"] == "uncertain"
        assert record["note"] == "no composer identified"
        assert record.get("refusal_kind") is None


def test_pending_replay_respects_replaced_session_before_warning_refusal(fake, tmp_path, capsys):
    message_id = _write_pending(tmp_path, session_id="ses-old-session")
    fake.views["dev-opencode"] = FIXTURE_TEXT
    assert say.retry_pending(record_id=message_id) == 0
    _assert_no_transport(fake)
    output = capsys.readouterr().out
    assert "destination session changed" in output
    record = _only_record(tmp_path)
    assert record["state"] == "cancelled"
    assert "destination session changed" in record["note"]


def test_pending_replay_keeps_foreign_draft_untouched(fake, tmp_path, capsys):
    message_id = _write_pending(tmp_path)
    fake.views["dev-opencode"] = OPENCODE_DRAFT
    assert say.retry_pending(record_id=message_id) == 1
    _assert_no_transport(fake)
    output = capsys.readouterr().out
    assert "composer not empty" in output
    record = _only_record(tmp_path)
    assert record["state"] == "pending"
    assert record["note"] == "composer not empty"
    assert record["session_id"] == "ses-opencode"
    assert record["task_id"] == "Q-2017"


def test_refusal_is_terminal_so_later_replacement_or_foreign_draft_cannot_replay(fake, tmp_path, capsys):
    message_id = _write_pending(tmp_path)
    fake.views["dev-opencode"] = FIXTURE_TEXT
    assert say.retry_pending(record_id=message_id) == 1
    _assert_no_transport(fake)
    record = _only_record(tmp_path)
    _assert_warning_refusal(record)
    fake.members["dev-opencode"]["session_id"] = "ses-replacement"
    fake.views["dev-opencode"] = OPENCODE_DRAFT
    capsys.readouterr()
    assert say.retry_pending() == 0
    assert "No pending messages for dev-codex." in capsys.readouterr().out
    _assert_no_transport(fake)
    assert _only_record(tmp_path)["state"] == "failed"
