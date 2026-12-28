"""Q-1881: old records expire or reconcile instead of replaying on --pending."""
from __future__ import annotations

import datetime
import json
import uuid
from pathlib import Path

import pytest

from hx import devin, host, say, say_intent, say_receipts
from hx.__main__ import main


def _member(name, role=None, kind="codex", status="idle", address="t1"):
    team = name.rsplit("-", 1)[0]
    return host.Member(
        name=name, team=team, role=role or name.rsplit("-", 1)[-1],
        kind=kind, status=status, cwd="C:\\repo", address=address,
        session_id=f"ses-{name}", session_reason=None, focused=None, turn=4,
    )


EMPTY = {
    "codex": "\u276f \n\n  gpt-5.2-codex high \u00b7 91% context left",
    "devin": "\u276d Guide Devin while it works\n" + "\u2500" * 20
             + "\nSWE-2 High \u00b7 accept edits",
    "opencode": "\u2503  \nBuild \u00b7 opencode",
}


class FakeHc:

    def __init__(self):
        self.members = {
            "dev-codex": _member("dev-codex", address="t9"),
            "dev-lead": _member("dev-lead", role="lead", kind="claude", address="t24"),
            "dev-opencode": _member("dev-opencode", kind="opencode", address="t13"),
            "dev-devin": _member("dev-devin", kind="devin", address="t46"),
        }
        self.own_member = self.members["dev-codex"]
        self.sent = []
        self.keys = []
        self.views = {}
        self.on_send = None
        self.advance = False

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

    def send_checked(self, name, text, **_):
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
        empty = EMPTY.get(self.members[name]["kind"], "some output\n>")
        text = self.views.get(name, empty)
        if isinstance(text, host.ReadText):
            return text
        return host.ReadText(text, complete=True, how="screen")

    def press(self, member, *keys):
        self.keys.append(list(keys))
        return True


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeHc:
    monkeypatch.setattr(say_receipts, "SUBMIT_POLL_SECONDS", 0.03)
    monkeypatch.setattr(say_receipts, "KEY_SETTLE_SECONDS", 0.005)
    monkeypatch.setattr(say_intent, "RESUBMIT_WAIT_SECONDS", 0.03)
    monkeypatch.setattr(say_receipts, "POLL_INTERVAL_SECONDS", 0.002)
    monkeypatch.setattr(say_intent, "_resubmit_wait_seconds", lambda policy: 0.03)
    hc = FakeHc()
    monkeypatch.setenv("HC_TERMINAL_ID", "t9")
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_LEDGER_PATH", str(tmp_path / ".hx" / "ledger.json"))
    monkeypatch.setenv("HX_LOCK_PATH", str(tmp_path / ".hx" / "ledger.lock"))
    monkeypatch.setattr(host, "detect", lambda: hc)
    monkeypatch.setattr(say, "_under_pressure", lambda name: False)
    monkeypatch.setattr(devin, "pane_denied_line", lambda name: "")
    return hc


def _ago(**kwargs) -> str:
    return (datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(**kwargs)).isoformat()


def _record(tmp_path: Path, body: str = "stale brief", **fields) -> Path:
    message_id = fields.pop("id", uuid.uuid4().hex)
    created_at = fields.pop("created_at", _ago(minutes=5))
    sender = fields.pop("sender", "dev-codex")
    sender_key = fields.pop("sender_key", sender.replace("-", "__", 1))
    target = fields.pop("target", "dev-lead")
    record = {
        "id": message_id,
        "sender": sender,
        "sender_key": sender_key,
        "target": target,
        "body": body,
        "text": f"[team from {sender}] {body}",
        "created_at": created_at,
        "updated_at": created_at,
        "state": "pending",
        "delivered": False,
        "delivered_at": None,
    }
    record.update(fields)
    directory = tmp_path / ".hx" / "outbox" / sender_key
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{message_id}.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def _state(path: Path) -> str:
    return json.loads(path.read_text(encoding="utf-8"))["state"]


def test_case1_finished_brief_pointer_expires_never_resent(fake, tmp_path, monkeypatch, capsys):
    fake.own_member = fake.members["dev-lead"]
    monkeypatch.setattr(say_intent, "_jotarium_status", lambda ref: "done" if ref == "Q-1854" else None)
    body = ("New brief: read C:/repo/.hx/briefs/Q-1846-fix1.md and do exactly that.")
    path = _record(
        tmp_path, body=body, sender="dev-lead", sender_key="dev__lead",
        target="dev-opencode", state="queued-busy", task_id="Q-1854",
    )

    assert say.retry_pending() == 0
    assert fake.sent == []
    assert _state(path) == "expired"
    output = capsys.readouterr().out
    assert "Q-1854 is done" in output
    assert path.stem in output


def test_case2_devin_busy_with_staged_paste_is_not_delivery(fake, tmp_path, capsys):
    member = fake.members["dev-devin"]
    fake.on_send = lambda name: (
        member.update(status="working"),
        fake.views.update({name: (
            "\u276d <hc from=\"t9\">[team from dev-codex] brief ends\n"
            "  here</hc>\n" + "\u2500" * 20 + "\nSWE-2 High \u00b7 accept edits"
        )}),
    )
    assert say.say("devin", "brief ends here") == 1
    assert capsys.readouterr().out.endswith("pending (paste still staged after enter)\n")
    assert fake.keys == [["enter"]]
    records = [json.loads(path.read_text(encoding="utf-8"))
               for path in (tmp_path / ".hx" / "outbox" / "dev__codex").glob("*.json")]
    record = next(record for record in records if record.get("body") == "brief ends here")
    assert record["state"] == "pending"
    assert len(fake.sent) == 1


def test_case3_old_accepted_lead_report_expires_never_reprinted(fake, tmp_path, capsys):
    fake.own_member = fake.members["dev-lead"]
    body = "[team report from dev-codex] STATUS: done\nQ-1883 report body"
    path = _record(
        tmp_path, body=body, sender="dev-codex", sender_key="dev__codex",
        target="dev-lead", state="accepted", created_at=_ago(hours=3),
    )

    assert main(["say", "--pending"]) == 0
    assert fake.sent == []
    assert _state(path) == "expired"
    output = capsys.readouterr().out
    assert "lead report older than 2h" in output
    assert body not in output


def test_pending_retry_resends_when_target_history_copy_predates_send(
        fake, tmp_path, capsys):
    history = "[team from dev-codex] brief ends here"
    view = "\n".join([
        history,
        "\u2500" * 20,
        "\u276d Guide Devin while it works",
        "\u2500" * 20,
        "SWE-2 High \u00b7 accept edits",
    ])
    fake.views["dev-devin"] = view
    path = _record(
        tmp_path, body="brief ends here", sender="dev-codex", sender_key="dev__codex",
        target="dev-devin", text=history,
    )
    fake.advance = True

    assert say.retry_pending() == 0
    assert fake.sent == [("dev-devin", history)]
    assert _state(path) == "delivered"
    assert "submitted" in capsys.readouterr().out


def test_dry_run_cli_classifies_without_changing_records(fake, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(say_intent, "_jotarium_status", lambda ref: "done" if ref == "Q-99" else None)
    outbox = tmp_path / ".hx" / "outbox"
    cases = {
        "old-pointer": _record(
            outbox.parent.parent, id="old-pointer", state="pending",
            target="dev-opencode", sender="dev-lead", sender_key="dev__lead",
            body="New brief: read C:/repo/.hx/briefs/Q-1.md and do exactly that.",
            created_at=_ago(hours=25),
        ),
        "done-pointer": _record(
            outbox.parent.parent, id="done-pointer", state="queued-busy",
            target="dev-opencode", sender="dev-lead", sender_key="dev__lead",
            body="New brief: read C:/repo/.hx/briefs/Q-99.md and do exactly that.",
            task_id="Q-99", created_at=_ago(minutes=2),
        ),
        "old-report": _record(
            outbox.parent.parent, id="old-report", state="accepted",
            target="dev-lead", sender="dev-codex", sender_key="dev__codex",
            body="[team report from dev-codex] STATUS: done",
            created_at=_ago(hours=3),
        ),
        "fresh-pending": _record(
            outbox.parent.parent, id="fresh-pending", state="pending",
            target="dev-opencode", sender="dev-codex", sender_key="dev__codex",
            body="plain fresh brief", created_at=_ago(minutes=1),
        ),
        "fresh-uncertain": _record(
            outbox.parent.parent, id="fresh-uncertain", state="uncertain",
            target="dev-opencode", sender="dev-codex", sender_key="dev__codex",
            body="plain uncertain brief", created_at=_ago(minutes=1),
        ),
    }
    before = {name: path.read_text(encoding="utf-8") for name, path in cases.items()}
    assert main(["say", "--dry-run", "--outbox-root", str(outbox)]) == 0
    output = capsys.readouterr().out
    assert "expire 3 keep 1 resend 1" in output
    assert "old-pointer" in output and "done-pointer" in output
    assert "old-report" in output
    for name, path in cases.items():
        assert path.read_text(encoding="utf-8") == before[name]
