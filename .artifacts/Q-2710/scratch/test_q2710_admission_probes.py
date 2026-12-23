"""Q-2710 scratch synthetic probes against hx/seat_free.py on base bc65b0ae.

Each probe constructs one hostile/adversarial fixture using the existing
test_seat_free.py fake-host pattern, runs the real inspect(), and asserts the
IDEAL safe-close behavior (refusal, exit 3). A FAILING probe is a measured
reproduction: the implementation incorrectly accepts. Exact observed
exit/reason recorded in the report either way. Scratch only — no product edits.
"""
from __future__ import annotations

import datetime
import json
from pathlib import Path

import pytest

from hx import host, seat_free

OPENCODE_EMPTY = "\u2503  \nBuild \u00b7 opencode"


def _member(name, *, kind="opencode", status="idle", address="t12", pid=1012,
            session="ses-opencode", cwd="C:\\repo", created_ms=1, session_reason="v2 binding"):
    team, role = name.rsplit("-", 1)
    return host.Member(
        name=name, team=team, role=role, kind=kind, status=status, cwd=str(cwd),
        address=address, session_id=session, session_reason=session_reason, focused=None,
        turn=1, created_ms=created_ms, pid=pid,
    )


class FakeHost:
    def __init__(self, project):
        self.members = {
            "dev-lead": _member("dev-lead", kind="claude", address="t1", pid=1001,
                                session="ses-lead", cwd=project),
            "dev-opencode": _member("dev-opencode", cwd=project),
        }
        self.screens = {"dev-opencode": OPENCODE_EMPTY}
        self.reads = {}

    def own(self):
        return self.members["dev-lead"]

    def team(self, prefix):
        return {n: m for n, m in self.members.items() if n.startswith(prefix)}

    def info(self, name):
        return self.members[name]

    def read(self, name, lines=60):
        if name in self.reads:
            return self.reads[name]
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
    return fake, project


def _now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _write_record(project: Path, sender: str, record: dict) -> Path:
    directory = project / ".hx" / "outbox" / sender
    directory.mkdir(parents=True, exist_ok=True)
    message_id = record.setdefault("id", "a" * 32)
    path = directory / f"{message_id}.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def run():
    return seat_free.inspect("opencode")


# 1. incomplete composer capture — hc marks the read incomplete yet a screen-
#    shaped partial capture is accepted as proof of an empty composer.
def test_probe_incomplete_capture_accepted(seat):
    fake, project = seat
    fake.reads["dev-opencode"] = host.ReadText(OPENCODE_EMPTY, complete=False, how="screen")
    result = run()
    assert result["free"] is False, f"INCORRECTLY ACCEPTED: {result}"


# 2. zero PID — not a real process, must fail identity proof.
def test_probe_zero_pid(seat):
    fake, project = seat
    fake.members["dev-opencode"]["pid"] = 0
    result = run()
    assert result["free"] is False, f"INCORRECTLY ACCEPTED: {result}"


# 3. missing created_ms — no window generation, replacement undetectable.
def test_probe_missing_created_ms(seat):
    fake, project = seat
    fake.members["dev-opencode"]["created_ms"] = None
    result = run()
    assert result["free"] is False, f"INCORRECTLY ACCEPTED: {result}"


# 4. missing session — no session proof at all.
def test_probe_missing_session(seat):
    fake, project = seat
    fake.members["dev-opencode"]["session_id"] = None
    result = run()
    assert result["free"] is False, f"INCORRECTLY ACCEPTED: {result}"


# 5. devin pane alias — invariant across same-address reset, not a provider session.
def test_probe_devin_pane_alias(seat):
    fake, project = seat
    fake.members["dev-opencode"]["kind"] = "devin"
    fake.members["dev-opencode"]["session_id"] = "devin-pane:t12"
    fake.members["dev-opencode"]["session_reason"] = "devin-pane fallback"
    fake.screens["dev-opencode"] = ""
    fake.reads["dev-opencode"] = host.ReadText(
        "\u276d \n" + "\u2500" * 12 + "\n", complete=True, how="screen")
    result = run()
    # ideal: refused — the alias cannot prove the provider session
    assert result["free"] is False, f"INCORRECTLY ACCEPTED: {result}"


# 6. outbound unresolved uncertain — seat is the SENDER, not the target.
def test_probe_outbound_uncertain_sender(seat):
    fake, project = seat
    _write_record(project, "dev__opencode", {
        "id": "f" * 32, "sender": "dev-opencode", "target": "dev-lead",
        "body": "half-sent report", "state": "uncertain",
        "session_id": "ses-opencode", "created_at": _now(),
    })
    result = run()
    assert result["free"] is False, f"INCORRECTLY ACCEPTED: {result}"


# 7. queue discovery failure — seat cwd missing; roots() skips it silently,
#    hiding a pending brief in that project.
def test_probe_discovery_silent_skip(seat, tmp_path):
    fake, project = seat
    other = tmp_path / "ghost"
    (other / ".hx" / "outbox").mkdir(parents=True)
    _write_record(other, "dev__lead", {
        "id": "b" * 32, "sender": "dev-lead", "target": "dev-opencode",
        "body": "Read .hx/briefs/Q-9.md", "state": "pending",
        "session_id": "ses-opencode", "created_at": _now(),
    })
    fake.members["dev-opencode"]["cwd"] = str(tmp_path / "does-not-exist")
    fake.members["dev-lead"]["cwd"] = str(tmp_path / "also-missing")
    result = run()
    assert result["free"] is False, f"INCORRECTLY ACCEPTED: {result}"


# 8. positive pin — discovery machinery itself raising must refuse (correct today).
def test_pin_queue_error_refuses(seat, monkeypatch):
    fake, project = seat
    from hx import say_queue
    monkeypatch.setattr(say_queue, "roots", lambda roster: 1/0)
    result = run()
    assert result["free"] is False and result["reason"] == "cannot read queue"
