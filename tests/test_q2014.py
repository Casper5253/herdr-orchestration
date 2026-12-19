"""Q-2014 failing-first: delivery-aware brief Report contract.

A valid kickoff-shaped `Report: hx say sol1` line is metadata naming the report
owner. For one-off delivery the worker cannot run hx say; the line must be
accepted as metadata (the one-off reports through its final message/stdout).
For interactive delivery the owner validation must be preserved exactly.
"""
import json
from pathlib import Path

import pytest

from hx import briefs, capability, host, ocrun, say, seat_memory, team_structure


# ---------- interactive roster harness (same shape as test_q2013) ----------

TERMINALS = {
    "lead": "t5n", "astra": "t8m", "sol1": "t8n", "sol2": "t8r",
    "cloud1": "t8p", "cloud2": "t8s", "opencode": "t8w", "astra-deep": "t8t",
}
KINDS = {
    "lead": "claude", "astra": "codex", "sol1": "codex", "sol2": "codex",
    "cloud1": "devin", "cloud2": "devin", "opencode": "opencode", "astra-deep": "codex",
}


def member(role, terminal=None, *, status="idle", session="session-19dec"):
    name = f"dev-{role}"
    return host.Member(
        name=name, team="dev", role=role, kind=KINDS[role], status=status,
        cwd="C:\\repo", address=terminal or TERMINALS[role], session_id=session,
        session_reason="synthetic verified binding", focused=None, turn=4,
    )


def roster():
    return {f"dev-{role}": member(role) for role in TERMINALS}


class RosterHc(host.HcHost):
    def __init__(self, members, own_role="sol1"):
        super().__init__(members[f"dev-{own_role}"]["address"])
        self.members = members
        self.own_role = own_role
        self.sent = []

    def own(self):
        return self.members[f"dev-{self.own_role}"]

    def all_members(self):
        return list(self.members.values())

    def team(self, prefix):
        return {row["name"]: row for row in self.members.values() if row["name"].startswith(prefix)}

    def info(self, name):
        return self.members[name]

    def read(self, name, lines=200):
        kind = self.members[name]["kind"]
        return {"codex": "› \n\n  gpt-6.2-sol medium · 91% context left\n",
                "devin": "❭ Guide Devin while it works\n" + "─" * 20 + "\nSWE-2 High · accept edits",
                "opencode": "┃  \nBuild · opencode"}.get(kind, "idle\n")

    def read_address(self, address, lines=200):
        row = next(member for member in self.members.values() if member["address"] == address)
        return self.read(row["name"], lines)

    def send(self, name, text):
        return 0

    def send_checked(self, name, text, **_):
        self.sent.append((name, text))
        self.members[name]["turn"] += 1
        return host.SendResult(started=True, status=self.members[name]["status"], turn=4, ended=False, reason=None)

    def send_slash(self, member, command):
        return True

    def press(self, member, *keys):
        return True


@pytest.fixture
def v1_host(monkeypatch, tmp_path):
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(say.paths, "hx_dir", lambda: tmp_path / ".hx")
    monkeypatch.setattr(say, "SUBMIT_POLL_SECONDS", 0.01)
    monkeypatch.setattr(say, "KEY_SETTLE_SECONDS", 0.001)
    monkeypatch.setattr(say, "RESUBMIT_WAIT_SECONDS", 0.01)
    monkeypatch.setattr(say, "POLL_INTERVAL_SECONDS", 0.001)
    monkeypatch.setattr(say, "_resubmit_wait_seconds", lambda policy: 0.01)
    monkeypatch.setattr(say, "_under_pressure", lambda name: False)
    monkeypatch.setattr(say, "_over_pace", lambda name, body: False)
    monkeypatch.setattr(seat_memory, "record", lambda *args: {"free_gb": 4.0})
    monkeypatch.setattr(team_structure, "cloud_pane_problem", lambda *args: None)
    monkeypatch.setattr("hx.usage.live_members", lambda: [])
    monkeypatch.setattr("hx.usage.free_memory_gb", lambda: 3.0)
    members = roster()
    for row in members.values():
        row["cwd"] = str(tmp_path)
    hc = RosterHc(members)
    monkeypatch.setattr(host, "detect", lambda: hc)
    return hc


def valid_brief(tmp_path, report_line, *, name="Q-2014.md", ref="Q-2014"):
    brief = tmp_path / ".hx" / "briefs" / name
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text(
        f"Jotarium: {ref}\n"
        "Outside check: focused tests pass.\n"
        "Invariants: existing safeguards pass.\n"
        "Blast radius: hx/capability.py.\n"
        + report_line,
        encoding="utf-8",
    )
    return brief


# ---------- the failing-first roundtrip ----------

@pytest.mark.parametrize("worker", ["devin", "opencode"])
def test_kickoff_report_roundtrip(worker, tmp_path, monkeypatch):
    """I-156: a valid kickoff-shaped Report line must not be refused as a
    denied command in one-off admission; the one-off reports through its
    final message. Interactive owner validation must be preserved."""
    monkeypatch.setattr("hx.usage.live_members", lambda: [])
    monkeypatch.setattr("hx.usage.free_memory_gb", lambda: 3.0)
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    brief = valid_brief(tmp_path, "Report: hx say sol1\n")
    prompt = (
        f"You are a one-off worker. New brief: read {brief} and do exactly that.\n\n"
        + brief.read_text(encoding="utf-8")
    )

    launched = {}

    def fake_execute(cmd, cwd, timeout, env=None):
        launched["execute"] = True
        stream = json.dumps({"type": "text", "part": {"text": "STATUS: done. WHY: synthetic."}})
        return 0, stream, "", False, True

    monkeypatch.setattr(ocrun, "execute", fake_execute)
    monkeypatch.setattr(ocrun, "run_visible", lambda *a, **k: pytest.fail("window launched"))
    def fake_run_devin(*args, **kwargs):
        launched["devin"] = True
        return {
            "ok": True, "failure": None, "worker": "devin",
            "final_message": "[team report from ocrun-devin-q2014]\nSTATUS: done. WHY: synthetic.",
        }

    # fake local Devin runner: admission and the one-off reporting path only
    monkeypatch.setattr(ocrun, "run_devin", fake_run_devin)

    result = ocrun.run(
        prompt, "test-model", worker=worker, cwd=tmp_path, policy={},
        routing_log=tmp_path / "routing.jsonl",
    )
    admission = (result.get("failure") or {}).get("kind") == "admission"
    assert not admission, (
        "I-156 regression: a valid kickoff Report line must be accepted as metadata "
        f"for one-off delivery, refused as: {(result.get('failure') or {}).get('reason')}"
    )
    assert result["ok"] is True or launched or result.get("final_message") is not None, (
        "the one-off must reach its stdout/final-message reporting path"
    )


def test_interactive_own_sol_report_owner_still_passes(v1_host, tmp_path):
    brief = valid_brief(tmp_path, "Report: hx say sol1\n")
    v1_host.own_role = "sol1"
    assert say.say("cloud1", f"New brief: read {brief} and do exactly that.") == 0
    assert [name for name, _ in v1_host.sent] == ["dev-cloud1"]


def test_interactive_wrong_owner_still_refused(v1_host, tmp_path):
    brief = valid_brief(tmp_path, "Report: hx say sol2\n")
    v1_host.own_role = "sol1"
    with pytest.raises(briefs.BriefError):
        say.say("cloud1", f"New brief: read {brief} and do exactly that.")
    assert v1_host.sent == []


def test_interactive_conflicting_owners_still_refused(v1_host, tmp_path):
    brief = valid_brief(tmp_path, "Report: hx say sol1\nReport: hx say sol2\n")
    v1_host.own_role = "sol1"
    with pytest.raises(briefs.BriefError, match="[Cc]onflicting"):
        say.say("cloud1", f"New brief: read {brief} and do exactly that.")
    assert v1_host.sent == []


def test_flat_team_behavior_preserved(tmp_path):
    # without team_v1 ownership structure there is no expected owner: no validation
    destination = member("cloud1")
    assert say._expected_report_owner(destination, {}, roster()) is None


# ---------- one-off acceptance is narrow: every abuse shape stays denied ----------

@pytest.mark.parametrize("worker", ["devin", "opencode", "codex"])
def test_one_off_valid_report_metadata_accepted(worker, tmp_path):
    findings = capability.prompt_findings(
        worker, "Report: hx say sol1\nNow do the work.", tmp_path, {}, one_off=True)
    denied = [f for f in findings if f["kind"] == "denied-command"]
    assert not denied, f"valid metadata must be accepted for one-off, got {denied}"


@pytest.mark.parametrize("prompt", [
    "hx say sol1 done",                      # declared command in ordinary work body
    "Run `hx say sol1 done`.",               # inline command
    "Report: hx say sol1 done",              # appended command after the owner
    'Report: hx say sol1 "leak"',            # appended argument after the owner
    "Report: hx say sol1; rm -rf x",         # appended chained command
])
@pytest.mark.parametrize("worker", ["devin", "opencode", "codex"])
def test_one_off_abuse_shapes_still_denied(worker, prompt, tmp_path):
    findings = capability.prompt_findings(worker, prompt, tmp_path, {}, one_off=True)
    assert any(f["rule"] == "Exec(hx say)" for f in findings), (
        f"{prompt!r} must stay denied for one-off delivery"
    )


@pytest.mark.parametrize("worker", ["devin", "opencode", "codex"])
def test_one_off_fenced_injection_still_denied(worker, tmp_path):
    prompt = "Report: hx say sol1\n\n```\nhx say sol1 injected\n```\n"
    findings = capability.prompt_findings(worker, prompt, tmp_path, {}, one_off=True)
    assert any(f["rule"] == "Exec(hx say)" for f in findings), (
        "a fenced hx say injection must still be detected"
    )


@pytest.mark.parametrize("worker", ["devin", "opencode", "codex"])
def test_one_off_multiline_injection_still_denied(worker, tmp_path):
    prompt = "Report: hx say sol1\nhx say sol1 smuggled\n"
    findings = capability.prompt_findings(worker, prompt, tmp_path, {}, one_off=True)
    assert any(f["rule"] == "Exec(hx say)" for f in findings), (
        "a second line carrying the command must still be detected"
    )
