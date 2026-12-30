"""Q-2014 failing-first: delivery-aware brief Report contract.

A valid kickoff-shaped `Report: hx say sol1` line is metadata naming the
expected report owner. Interactive workers run the command themselves, so
the owner validation must keep accepting exactly that shape. One-off workers
cannot run hx say at all: for one-off delivery the same line must be accepted
as metadata (the worker reports through its final message/stdout), never
scanned as a denied command — while every actual command spelling stays
denied. I-156 is the admission refusal of exactly such a valid line.
"""
import json
from pathlib import Path

import pytest

from hx import briefs, capability, host, ocrun, say, say_intent, say_receipts, seat_memory, team_structure
from screen_helpers import screen_text


# ---------- synthetic interactive roster (same conventions as test_q2013) ----------

TERMINALS = {
    "lead": "t5n", "sol-orch": "t8m", "sol1": "t8n", "sol2": "t8r",
    "cloud1": "t8p", "cloud2": "t8s", "astra-deep": "t8t",
}
KINDS = {
    "lead": "claude", "sol-orch": "codex", "sol1": "codex", "sol2": "codex",
    "cloud1": "devin", "cloud2": "devin", "astra-deep": "codex",
}
KIND_EMPTY = {
    "codex": "› \n\n  gpt-6.2-sol medium · 91% context left\n",
    "devin": "❭ Guide Devin while it works\n" + "─" * 20 + "\nSWE-2 High · accept edits",
    "opencode": "┃  \nBuild · opencode",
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
    """Fake host: records sends, never touches a live terminal."""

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
        return screen_text(KIND_EMPTY.get(self.members[name]["kind"], "idle\n"))

    def read_address(self, address, lines=200):
        row = next(row for row in self.members.values() if row["address"] == address)
        return self.read(row["name"], lines)

    def send(self, name, text):
        return 0

    def send_checked(self, name, text, **_):
        self.sent.append((name, text))
        self.members[name]["turn"] += 1
        return host.SendResult(
            started=True, status=self.members[name]["status"], turn=4, ended=False, reason=None)

    def send_slash(self, member, command):
        return True

    def press(self, member, *keys):
        return True


@pytest.fixture
def v1_host(monkeypatch, tmp_path):
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(say.paths, "hx_dir", lambda: tmp_path / ".hx")
    monkeypatch.setattr(say_receipts, "SUBMIT_POLL_SECONDS", 0.01)
    monkeypatch.setattr(say_receipts, "KEY_SETTLE_SECONDS", 0.001)
    monkeypatch.setattr(say_intent, "RESUBMIT_WAIT_SECONDS", 0.01)
    monkeypatch.setattr(say_receipts, "POLL_INTERVAL_SECONDS", 0.001)
    monkeypatch.setattr(say_intent, "_resubmit_wait_seconds", lambda policy: 0.01)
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
        f"Project: {tmp_path}\n"
        "Invariants: existing safeguards pass.\n"
        "Blast radius: hx/capability.py.\n"
        + report_line,
        encoding="utf-8",
    )
    return brief


# ---------- the failing-first roundtrip ----------

@pytest.mark.parametrize("worker", ["devin", "opencode"])
def test_kickoff_report_roundtrip(worker, tmp_path, monkeypatch):
    """I-156: a valid kickoff-shaped `Report: hx say sol1` line embedded in a
    one-off prompt must pass admission — it is metadata, not a command — and
    the one-off must reach its stdout/final-message reporting path. No send,
    no real runner: fake hosts and fake local runners only."""
    monkeypatch.setattr("hx.usage.live_members", lambda: [])
    monkeypatch.setattr("hx.usage.free_memory_gb", lambda: 3.0)
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    brief = valid_brief(tmp_path, "Report: hx say sol1\n")
    prompt = (
        f"You are a one-off worker. New brief: read {brief} and do exactly that.\n\n"
        + brief.read_text(encoding="utf-8")
    )

    def fake_execute(cmd, cwd, timeout, env=None):
        stream = json.dumps({"type": "text", "part": {"text": "STATUS: done. WHY: synthetic."}})
        return 0, stream, "", False, True

    def fake_run_devin(*args, **kwargs):
        return {
            "ok": True, "failure": None, "worker": "devin",
            "final_message": "[team report from ocrun-devin-q2014]\nSTATUS: done. WHY: synthetic.",
        }

    monkeypatch.setattr(ocrun, "execute", fake_execute)
    monkeypatch.setattr(ocrun, "run_visible", lambda *a, **k: pytest.fail("window launched"))
    # fake local Devin runner: admits the prompt and reports in-process
    monkeypatch.setattr(ocrun, "run_devin", fake_run_devin)

    result = ocrun.run(
        prompt, "test-model", worker=worker, cwd=tmp_path, policy={},
        routing_log=tmp_path / "routing.jsonl",
    )
    failure = result.get("failure") or {}
    assert failure.get("kind") != "admission", (
        "I-156 regression: a valid kickoff Report line must be accepted as metadata "
        f"for one-off delivery, but admission refused: {failure.get('reason')}"
    )
    assert result.get("ok") is True or result.get("final_message"), (
        "the one-off must reach its stdout/final-message reporting path"
    )


# ---------- interactive direction preserved ----------

def test_interactive_own_sol_report_owner_passes(v1_host, tmp_path):
    brief = valid_brief(tmp_path, "Report: hx say sol1\n")
    v1_host.own_role = "sol1"
    assert say.say("cloud1", f"New brief: read {brief} and do exactly that.") == 0
    assert [name for name, _ in v1_host.sent] == ["dev-cloud1"]


def test_interactive_wrong_owner_refused(v1_host, tmp_path):
    brief = valid_brief(tmp_path, "Report: hx say sol2\n")
    v1_host.own_role = "sol1"
    with pytest.raises(briefs.BriefError):
        say.say("cloud1", f"New brief: read {brief} and do exactly that.")
    assert v1_host.sent == []


def test_interactive_conflicting_owners_refused(v1_host, tmp_path):
    brief = valid_brief(tmp_path, "Report: hx say sol1\nReport: hx say sol2\n")
    v1_host.own_role = "sol1"
    with pytest.raises(briefs.BriefError, match="[Cc]onflicting"):
        say.say("cloud1", f"New brief: read {brief} and do exactly that.")
    assert v1_host.sent == []


def test_interactive_missing_owner_refused(v1_host, tmp_path):
    brief = valid_brief(tmp_path, "")
    v1_host.own_role = "sol1"
    with pytest.raises(briefs.BriefError):
        say.say("cloud1", f"New brief: read {brief} and do exactly that.")
    assert v1_host.sent == []


def test_flat_team_behavior_preserved(tmp_path):
    # without v1 ownership structure there is no expected owner and no validation
    destination = member("cloud1")
    assert say._expected_report_owner(destination, {}, roster()) is None


# ---------- one-off acceptance is narrow: every command shape stays denied ----------

@pytest.mark.parametrize("worker", ["devin", "opencode", "codex"])
def test_one_off_valid_report_metadata_accepted(worker, tmp_path):
    findings = capability.prompt_findings(
        worker, "Report: hx say sol1\nNow do the work.", tmp_path, {}, one_off=True)
    denied = [f for f in findings if f["kind"] == "denied-command"]
    assert not denied, f"valid metadata must be accepted for one-off delivery, got {denied}"


@pytest.mark.parametrize("prompt", [
    "hx say sol1 done",                       # declared command in the ordinary work body
    "Run `hx say sol1 done`.",                # inline command in prose
    "Report: hx say sol1 done",               # appended text after the owner token
    'Report: hx say sol1 "leak"',             # appended argument after the owner token
    "Report: hx say sol1; rm -rf x",          # appended chained command
    "Report: hx say sol1\nhx say sol1 smuggled",  # multi-line injection after valid metadata
])
@pytest.mark.parametrize("worker", ["devin", "opencode", "codex"])
def test_one_off_command_shapes_still_denied(worker, prompt, tmp_path):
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
