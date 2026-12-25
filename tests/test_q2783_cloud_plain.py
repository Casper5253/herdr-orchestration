from __future__ import annotations

import json
import subprocess
from pathlib import Path

from hx import host, say
from test_say_cloud_policy import cloud_host, _published_brief_git, _Q2089_POINTER  # noqa: F401


class ProbeHc(host.HcHost):

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[tuple[str, ...], dict[str, str] | None]] = []

    def _send_address(self, name: str) -> str:
        return "t84"

    def _run(self, *args: str, timeout: float = 30,
             env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        self.calls.append((args, env))
        result = {"started": True, "status": "working", "turn": 1}
        return subprocess.CompletedProcess(args, 0, json.dumps(result), "")


def test_hc_send_plain_drops_terminal_caller_and_normal_keeps_it(monkeypatch):
    monkeypatch.setenv("HC_TERMINAL_ID", "t80")
    monkeypatch.setenv("HC_TERMINAL_SOCKET", "probe-socket")

    normal = ProbeHc()
    assert normal.send_checked("dev-cloud2", "normal")["turn"] == 1
    args, env = normal.calls[-1]
    assert args[:3] == ("send", "t84", "normal")
    assert env is None

    plain = ProbeHc()
    assert plain.send_checked("dev-cloud2", "plain", plain=True)["turn"] == 1
    args, env = plain.calls[-1]
    assert args[:3] == ("send", "t84", "plain")
    assert env is not None and "HC_TERMINAL_ID" not in env
    assert env["HC_TERMINAL_SOCKET"] == "probe-socket"


def test_q2783_cloud_is_plain_and_local_stays_wrapped_without_duplicates(cloud_host, monkeypatch):
    _published_brief_git(monkeypatch)
    detected = cloud_host.host
    detected.read_screen = (Path(__file__).parent / "fixtures" / "q1858-devin-idle.txt").read_text(encoding="utf-8")
    original = detected.send_checked
    sent: list[tuple[str, str, dict]] = []

    def send_checked(name, text, **kwargs):
        result = original(name, text, **kwargs)
        sender = detected.own()
        who = f"{sender['address']} {sender['name']}"
        wire = text if kwargs.get("plain") else f'<hc from="{who}">{text}</hc>'
        sent.append((name, wire, kwargs))
        return result

    detected.send_checked = send_checked

    assert say.say("cloud2", _Q2089_POINTER) == 0
    name, wire, kwargs = sent[-1]
    assert name == "dev-cloud2"
    assert kwargs.get("plain") is True
    assert "<hc from=" not in wire
    assert wire.startswith("[team from dev-sol2] Cloud brief Q-2090")
    record = next(item for item in say._all_records("dev__sol2") if item.get("target") == "dev-cloud2")
    assert record["state"] == "delivered" and record["receipt"] == "submitted"
    assert record["text"] == wire
    assert say.retry_pending_for(detected, "dev-cloud2")["considered"] == 0
    assert len(sent) == 1

    assert say.say("devin", "New brief: local pane work") == 0
    name, wire, kwargs = sent[-1]
    assert name == "dev-devin"
    assert not kwargs.get("plain")
    assert wire.startswith('<hc from="t80 dev-sol2">[team from dev-sol2] New brief: local pane work')
    record = next(item for item in say._all_records("dev__sol2") if item.get("target") == "dev-devin")
    assert record["state"] == "delivered"
    assert len(sent) == 2


def test_plain_devin_history_matches_the_receipt_block_and_other_text_does_not():
    full = (Path(__file__).parent / "fixtures" / "devin-composer" / "full-v3000.11.234.txt").read_text(encoding="utf-8")
    lines = full.splitlines()
    wrapped = "\n".join(lines[8:14])
    plain = wrapped.replace('<hc from="t9">', "").replace("</hc>", "")
    text = ("[team from dev-codex] Please use the synthetic worktree to review the requested fix, run the "
            "existing local checks, and report the exact outcome with the path to the saved evidence. Keep "
            "this fixture local. Denied for you (a denied call cancels your turn): sample-deploy, sample-push, "
            "sample-upload, sample-publish, sample-admin, sample-install, sample-release, sample-reset, "
            "sample-remove")
    assert say._history_message_count(wrapped, text) == 1
    assert say._history_message_count(plain, text) == 1
    assert say._history_message_count(plain.replace("Please use", "Please view"), text) == 0
    assert say._history_message_count("", text) == 0