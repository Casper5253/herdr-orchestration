"""Synthetic Q-2001 reserve/attach recovery probes."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from hx import host, usage
from hx.__main__ import main


def _completed(stdout: str, returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(["hc"], returncode, stdout, "")


def _terminal(address: str, role: str | None = None, *, state: str = "live") -> dict:
    labels = {"team": "dev", "role": role} if role else {}
    return {
        "address": address,
        "name": f"dev-{role}" if role else None,
        "state": state,
        "created_ms": 100,
        "labels": labels,
        "status": {"app": "devin" if role and role.startswith("cloud") else "codex", "state": "idle"},
        "foreground": None,
    }


def _member(role: str) -> dict:
    return {
        "team": "dev", "role": role, "name": f"dev-{role}",
        "address": f"t-{role}", "terminal": f"t-{role}",
        "status": "idle", "session_id": f"session-{role}",
    }


class FakeHc:
    def __init__(self, mode: str = "missing", *, hidden_finished: int = 0):
        self.mode = mode
        self.hidden_finished = hidden_finished
        self.terminals = {
            "t-lead": _terminal("t-lead", "lead"),
            "t-sol2": _terminal("t-sol2", "sol2"),
        }
        self.details: dict[str, dict] = {}
        self.race_registry: Path | None = None
        self.raced = False

    def run(self, args: tuple[str, ...], *, stdin_text: str | None = None) -> subprocess.CompletedProcess:
        command = args[0]
        if command == "ls":
            rows = [{"address": address} for address in self.terminals]
            return _completed(json.dumps({
                "terminals": rows, "hidden_finished": self.hidden_finished, "machines": [],
            }))
        if command == "connect":
            request = json.loads(stdin_text)
            assert request["method"] == "terminal.list"
            filters = (request.get("params") or {}).get("labels", {})
            rows = [dict(row) for row in self.terminals.values()
                    if row.get("state") == "live"
                    and all((row.get("labels") or {}).get(key) == value
                            for key, value in filters.items())]
            return _completed(json.dumps({
                "jsonrpc": "2.0", "id": request["id"], "result": {"terminals": rows},
            }))
        if command == "get":
            address = args[1]
            if self.race_registry is not None and address == "t-old" and not self.raced:
                self.raced = True
                data = json.loads(self.race_registry.read_text(encoding="utf-8"))
                data["slots"][0].update(holder_terminal="t-new", attach_reservation="changed-reservation")
                self.race_registry.write_text(json.dumps(data), encoding="utf-8")
            detail = self.details.get(address) or self.terminals.get(address)
            if detail is not None:
                return _completed(json.dumps(detail))
            if self.mode == "not_found":
                return _completed(json.dumps({"error": {
                    "hint": "see `hc ls --all`",
                    "kind": "not_found",
                    "message": f'no terminal "{address}"',
                }}), 3)
            if self.mode == "wrong_exit":
                return _completed(json.dumps({"error": {
                    "hint": "see `hc ls --all`",
                    "kind": "not_found",
                    "message": f'no terminal "{address}"',
                }}), 1)
            if self.mode == "wrong_kind":
                return _completed(json.dumps({"error": {
                    "hint": "temporary failure",
                    "kind": "unavailable",
                    "message": "hc is temporarily unavailable",
                }}), 3)
            if self.mode == "transient":
                return _completed(json.dumps({"error": {"kind": "unavailable"}}), 1)
            if self.mode == "malformed":
                return _completed("not json", 3)
            raise AssertionError(f"unexpected missing terminal mode {self.mode}")
        raise AssertionError(f"unexpected hc command {args}")


def _attached_registry() -> dict:
    return {"slots": [{
        "slot": "DEVIN-CLOUD-01", "session_id": "only-test-id", "billing_mode": "free",
        "status": "attached", "holder_name": "dev-cloud2", "holder_terminal": "t-old",
        "attach_reservation": "old-reservation",
    }]}


def _harness(tmp_path, monkeypatch, fake: FakeHc):
    from hx import cloud_worker

    registry = cloud_worker.registry_path()
    registry.write_text(json.dumps(_attached_registry()), encoding="utf-8")
    policy = usage.load_policy()
    monkeypatch.setattr(host, "detect", lambda: host.HcHost("t-lead"))
    monkeypatch.setattr(host.HcHost, "own", lambda self: _member("lead"))
    monkeypatch.setattr(
        host.HcHost, "_run",
        lambda self, *args, timeout=30, stdin_text=None: fake.run(args, stdin_text=stdin_text))
    monkeypatch.setattr(usage, "load_policy", lambda *args: policy)
    return registry, ["cloud", "worker", "reserve", "DEVIN-CLOUD-01", "--role", "cloud2", "--json"]


def _slot(registry: Path) -> dict:
    return json.loads(registry.read_text(encoding="utf-8"))["slots"][0]


def test_explicit_missing_holder_can_be_reclaimed(tmp_path, monkeypatch, capsys):
    fake = FakeHc("not_found", hidden_finished=1)
    registry, args = _harness(tmp_path, monkeypatch, fake)
    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    entry = _slot(registry)
    assert entry["status"] == "attaching"
    assert entry["session_id"] == "only-test-id"
    assert result["reservation"] != "old-reservation"


def test_finished_holder_visible_in_a_complete_roster_can_be_reclaimed(tmp_path, monkeypatch, capsys):
    fake = FakeHc(hidden_finished=0)
    fake.terminals["t-old"] = _terminal("t-old", state="finished")
    registry, args = _harness(tmp_path, monkeypatch, fake)
    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    entry = _slot(registry)
    assert entry["status"] == "attaching"
    assert entry["session_id"] == "only-test-id"
    assert result["reservation"] != "old-reservation"


@pytest.mark.parametrize("mode", ["malformed", "transient", "wrong_exit", "wrong_kind"])
def test_unproven_holder_read_failure_fails_closed(tmp_path, monkeypatch, capsys, mode):
    fake = FakeHc(mode, hidden_finished=1)
    registry, args = _harness(tmp_path, monkeypatch, fake)
    assert main(args) == 1
    entry = _slot(registry)
    assert entry["status"] == "attached"
    assert entry["holder_terminal"] == "t-old"
    assert entry["attach_reservation"] == "old-reservation"


def test_live_holder_is_refused(tmp_path, monkeypatch, capsys):
    fake = FakeHc()
    fake.terminals["t-old"] = _terminal("t-old")
    registry, args = _harness(tmp_path, monkeypatch, fake)
    assert main(args) == 1
    assert "is attached" in capsys.readouterr().err
    assert _slot(registry)["attach_reservation"] == "old-reservation"


def test_reclaim_race_preserves_the_changed_reservation(tmp_path, monkeypatch, capsys):
    fake = FakeHc()
    fake.details["t-old"] = _terminal("t-old", state="finished")
    registry, args = _harness(tmp_path, monkeypatch, fake)
    fake.race_registry = registry
    assert main(args) == 1
    entry = _slot(registry)
    assert entry["holder_terminal"] == "t-new"
    assert entry["attach_reservation"] == "changed-reservation"
