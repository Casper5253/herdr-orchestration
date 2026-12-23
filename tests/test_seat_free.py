from __future__ import annotations

import datetime
import json
from pathlib import Path

import pytest

from hx import host
from hx.__main__ import main

CODEX_EMPTY = "\u203a \n\n  gpt-5.2-codex high \u00b7 91% context left\n"
CODEX_DRAFT = "\u203a remind me to buy milk\n\n  gpt-5.2-codex high \u00b7 91% context left\n"
OPENCODE_EMPTY = "\u2503  \nBuild \u00b7 opencode"


def _member(name, *, kind="opencode", status="idle", address="t12", pid=1012,
            session="ses-opencode", cwd="C:\\repo"):
    team, role = name.rsplit("-", 1)
    return host.Member(
        name=name, team=team, role=role, kind=kind, status=status, cwd=str(cwd),
        address=address, session_id=session, session_reason="test", focused=None,
        turn=1, created_ms=1, pid=pid,
    )


class FakeHost:
    def __init__(self, project: Path):
        self.members = {
            "dev-lead": _member("dev-lead", kind="claude", address="t1", pid=1001,
                                session="ses-lead", cwd=project),
            "dev-opencode": _member("dev-opencode", cwd=project),
            "dev-codex": _member("dev-codex", kind="codex", address="t10", pid=1010,
                                 session="ses-codex", cwd=project),
        }
        self.screens = {"dev-opencode": OPENCODE_EMPTY, "dev-codex": CODEX_EMPTY}
        self.read_fail = set()
        self.calls = []

    def own(self):
        return self.members["dev-lead"]

    def team(self, prefix):
        return {name: member for name, member in self.members.items()
                if name.startswith(prefix)}

    def info(self, name):
        return self.members[name]

    def read(self, name, lines=60):
        self.calls.append(("read", name, lines))
        if name in self.read_fail:
            raise RuntimeError("screen unavailable")
        return self.screens.get(name, "")


@pytest.fixture
def seat(tmp_path, monkeypatch):
    project = tmp_path / "project"
    (project / ".git").mkdir(parents=True)
    (project / ".hx" / "outbox").mkdir(parents=True)
    fake = FakeHost(project)
    monkeypatch.setenv("HX_PROJECT_ROOT", str(project))
    monkeypatch.setenv("HX_LEASES_PATH", str(tmp_path / "leases.json"))
    monkeypatch.setattr(host, "detect", lambda: fake)
    return fake


def _write_record(project: Path, sender: str, record: dict) -> Path:
    directory = project / ".hx" / "outbox" / sender
    directory.mkdir(parents=True, exist_ok=True)
    message_id = record.setdefault("id", "a" * 32)
    path = directory / f"{message_id}.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def _now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def test_seat_free_prints_address_pid_session_and_reads_only(seat, capsys):
    assert main(["seat-free", "opencode", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["free"] is True
    assert result["reason"] is None
    assert result["name"] == "dev-opencode"
    assert result["address"] == "t12"
    assert result["pid"] == 1012
    assert result["session"] == "ses-opencode"
    assert seat.calls == [("read", "dev-opencode", 60)]
    assert main(["seat-free", "dev-opencode"]) == 0
    assert capsys.readouterr().out.strip() == (
        "free dev-opencode address=t12 pid=1012 session=ses-opencode")


def test_seat_free_refuses_working_without_reading_screen(seat, capsys):
    seat.members["dev-opencode"]["status"] = "working"
    assert main(["seat-free", "opencode", "--json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["free"] is False and result["reason"] == "working"
    assert seat.calls == []


def test_seat_free_refuses_draft(seat, capsys):
    seat.screens["dev-codex"] = CODEX_DRAFT
    assert main(["seat-free", "codex", "--json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["free"] is False and result["reason"] == "composer has text"


def test_seat_free_refuses_lease(seat, tmp_path, capsys):
    leases = tmp_path / "leases.json"
    leases.write_text(json.dumps({
        "sessions": {"ses-opencode": {"agent": "dev-opencode", "state": "compacting",
                                      "phase": "requested", "owner": "dev-lead",
                                      "token": "tok"}},
        "deliveries": {}, "files": {},
    }), encoding="utf-8")
    assert main(["seat-free", "opencode", "--json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["free"] is False and result["reason"] == "hx lease"


def test_seat_free_refuses_held_session_lease(seat, tmp_path, capsys):
    leases = tmp_path / "leases.json"
    leases.write_text(json.dumps({
        "sessions": {"dev-opencode": {"agent": "dev-opencode", "state": "held"}},
        "deliveries": {}, "files": {},
    }), encoding="utf-8")
    assert main(["seat-free", "opencode", "--json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["free"] is False and result["reason"] == "hx lease"


def test_seat_free_refuses_queued_brief_in_other_project(seat, tmp_path, capsys):
    other = tmp_path / "other"
    (other / ".hx" / "outbox").mkdir(parents=True)
    seat.members["dev-opencode"]["cwd"] = str(other)
    _write_record(other, "dev__lead", {
        "id": "b" * 32, "sender": "dev-lead", "target": "dev-opencode",
        "body": "Read .hx/briefs/Q-1.md", "state": "pending",
        "session_id": "ses-opencode", "created_at": _now(),
    })
    assert main(["seat-free", "opencode", "--json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["free"] is False and result["reason"] == "queued brief waiting"
    assert not (other / ".hx" / "drain-dev.json").exists()
    assert not (Path(seat.members["dev-lead"]["cwd"]) / ".hx" / "drain-dev.json").exists()


def test_seat_free_refuses_uncertain_message(seat, capsys):
    _write_record(Path(seat.members["dev-opencode"]["cwd"]), "dev__lead", {
        "id": "c" * 32, "sender": "dev-lead", "target": "dev-opencode",
        "body": "Read .hx/briefs/Q-2.md", "state": "uncertain",
        "session_id": "ses-opencode", "created_at": _now(),
    })
    assert main(["seat-free", "opencode", "--json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["free"] is False and result["reason"] == "uncertain message"


def test_seat_free_refuses_staged_message(seat, capsys):
    _write_record(Path(seat.members["dev-opencode"]["cwd"]), "dev__lead", {
        "id": "d" * 32, "sender": "dev-lead", "target": "dev-opencode",
        "body": "staged text", "state": "uncertain", "receipt": "staged",
        "session_id": "ses-opencode", "created_at": _now(),
    })
    assert main(["seat-free", "opencode", "--json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["free"] is False and result["reason"] == "staged message"


def test_seat_free_ignores_expired_queued_brief(seat, capsys):
    expired = (datetime.datetime.now(datetime.timezone.utc)
               - datetime.timedelta(hours=1)).isoformat()
    _write_record(Path(seat.members["dev-opencode"]["cwd"]), "dev__lead", {
        "id": "e" * 32, "sender": "dev-lead", "target": "dev-opencode",
        "body": "Read .hx/briefs/Q-3.md", "state": "pending",
        "session_id": "ses-opencode", "created_at": _now(), "expires_at": expired,
    })
    assert main(["seat-free", "opencode", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["free"] is True


def test_seat_free_refuses_unreadable_screen(seat, capsys):
    seat.read_fail.add("dev-opencode")
    assert main(["seat-free", "opencode", "--json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["free"] is False and result["reason"] == "cannot read screen"
