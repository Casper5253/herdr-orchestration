import json
from pathlib import Path

import pytest

from hx import briefs, host, say, say_intent, say_receipts, seat_memory, team_structure, usage
from screen_helpers import screen_text


CODEX_STATUS = "  gpt-6.2-sol medium · 91% context left"
CODEX_EMPTY = f"› \n\n{CODEX_STATUS}\n"
DEVIN_EMPTY = "❭ Guide Devin while it works\n" + "─" * 20 + "\nSWE-2 High · accept edits"
OPENCODE_EMPTY = "┃  \nBuild · opencode"
TERMINALS = {
    "lead": "t5n", "sol-orch": "t8m", "sol1": "t8n", "sol2": "t8r",
    "cloud1": "t8p", "cloud2": "t8s", "astra-deep": "t8t",
}
KINDS = {
    "lead": "claude", "sol-orch": "codex", "sol1": "codex", "sol2": "codex",
    "cloud1": "devin", "cloud2": "devin", "astra-deep": "codex",
}


def member(role, terminal=None, *, status="idle", session="session-18dec"):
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
        self.keys = []
        self.views = {}

    def own(self):
        return self.members[f"dev-{self.own_role}"]

    def all_members(self):
        return list(self.members.values())

    def team(self, prefix):
        return {row["name"]: row for row in self.members.values() if row["name"].startswith(prefix)}

    def info(self, name):
        return self.members[name]

    def read(self, name, lines=200):
        if name in self.views:
            return screen_text(self.views[name])
        kind = self.members[name]["kind"]
        taken = getattr(self, "taken", {}).get(name, "")
        return screen_text({"codex": taken + CODEX_EMPTY, "devin": DEVIN_EMPTY, "opencode": OPENCODE_EMPTY}.get(kind, "idle\n"))

    def read_address(self, address, lines=200):
        row = next(member for member in self.members.values() if member["address"] == address)
        return self.read(row["name"], lines)

    def send(self, name, text):
        return 0

    def send_checked(self, name, text, **_):
        self.sent.append((name, text))
        self.members[name]["turn"] += 1
        self.taken = getattr(self, "taken", {}) | {name: f'› <hc from="{self.own()["address"]}">{text}</hc>\n\n'}
        return host.SendResult(started=True, status=self.members[name]["status"], turn=4, ended=False, reason=None)

    def send_slash(self, member, command):
        return True

    def press(self, member, *keys):
        self.keys.append((member["name"], *keys))
        self.members[member["name"]]["turn"] += 1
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
    members = roster()
    for row in members.values():
        row["cwd"] = str(tmp_path)
    hc = RosterHc(members)
    monkeypatch.setattr(host, "detect", lambda: hc)
    return hc


def make_brief(tmp_path: Path, name: str, *, ref: str, report: str = "sol2",
               blast: str = "hx/say.py and focused tests only.") -> Path:
    brief = tmp_path / ".hx" / "briefs" / name
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text(
        f"Jotarium: {ref}\n"
        "Outside check: synthetic fixture passes.\n"
        f"Project: {tmp_path}\n"
        "Invariants: existing safeguards hold.\n"
        f"Blast radius: {blast}\n"
        f"Report: hx say {report}\n",
        encoding="utf-8",
    )
    return brief


def test_lead_mention_of_opencode_brief_path_is_not_a_brief_dispatch(v1_host, tmp_path):
    v1_host.own_role = "lead"
    make_brief(tmp_path, "Q-2100-earlier.md", ref="Q-2100", report="sol2")
    brief = make_brief(tmp_path, "Q-2100-opencode.md", ref="Q-2100", report="sol2")
    message = (f"Sol2: the OpenCode brief lives at {brief}; "
               "its Report line and Jotarium item belong to the OpenCode handoff, not to you yet.")
    assert say.say("sol2", message) == 0
    assert [name for name, _ in v1_host.sent] == ["dev-sol2"]
    assert message in v1_host.sent[0][1]
    records = say._all_records(say._sender_key(v1_host.members["dev-lead"]))
    record = next(record for record in records if record.get("body") == message)
    assert record["task_id"] is None


def test_quoted_mention_is_not_a_dispatch(v1_host, tmp_path):
    v1_host.own_role = "lead"
    make_brief(tmp_path, "Q-2100-earlier.md", ref="Q-2100", report="sol2")
    brief = make_brief(tmp_path, "Q-2100-opencode.md", ref="Q-2100", report="sol2")
    message = f'Sol2: the OpenCode brief is at "{brief}"; its Report line is not yours yet.'
    assert say.say("sol2", message) == 0
    assert [name for name, _ in v1_host.sent] == ["dev-sol2"]
    records = say._all_records(say._sender_key(v1_host.members["dev-lead"]))
    record = next(record for record in records if record.get("body") == message)
    assert record["task_id"] is None


def test_mention_does_not_check_report_owner_for_receiver(v1_host, tmp_path):
    v1_host.own_role = "lead"
    brief = make_brief(tmp_path, "Q-2106-opencode.md", ref="Q-2106", report="sol1")
    message = f"The OpenCode brief is at {brief}; its Report line names sol1."
    assert say._report_owner_error(message, v1_host.members["dev-cloud2"],
                                   say._policy(), v1_host.members) is None


def test_mention_retry_is_not_validated_as_a_brief(v1_host, tmp_path):
    v1_host.own_role = "lead"
    make_brief(tmp_path, "Q-2121-earlier.md", ref="Q-2121", report="sol2")
    brief = make_brief(tmp_path, "Q-2121-opencode.md", ref="Q-2121", report="sol2")
    sender = v1_host.members["dev-lead"]
    target = v1_host.members["dev-sol2"]
    body = f"The OpenCode brief is at {brief}; hold dispatch until the claim lands."
    path = say._write_outbox(say._sender_key(sender), sender["name"], target["name"],
                             body, body, session_id=target["session_id"])
    say._write_state(path, "queued-busy")
    outcome, note, _ = say._deliver(v1_host, sender, "sol2", body, path, retry=True,
                                    roster=v1_host.team("dev-"), ram={"free_gb": 4.0})
    assert outcome == "delivered", note
    assert [name for name, _ in v1_host.sent] == ["dev-sol2"]


def test_new_brief_follow_path_is_a_dispatch(v1_host, tmp_path):
    v1_host.own_role = "lead"
    make_brief(tmp_path, "Q-2100-prior.md", ref="Q-2100", report="sol2")
    brief = make_brief(tmp_path, "Q-2100-actual.md", ref="Q-2100", report="sol2")
    with pytest.raises(briefs.BriefError, match="reuses Jotarium Q-2100"):
        say.say("sol2", f"New brief: follow {brief} and do exactly that.")
    assert v1_host.sent == []


def test_new_brief_bare_path_is_a_dispatch(v1_host, tmp_path):
    v1_host.own_role = "lead"
    make_brief(tmp_path, "Q-2100-prior.md", ref="Q-2100", report="sol2")
    brief = make_brief(tmp_path, "Q-2100-bare.md", ref="Q-2100", report="sol2")
    with pytest.raises(briefs.BriefError, match="reuses Jotarium Q-2100"):
        say.say("sol2", f"New brief: {brief}")
    assert v1_host.sent == []


def test_new_brief_quoted_path_is_a_dispatch(v1_host, tmp_path):
    v1_host.own_role = "lead"
    make_brief(tmp_path, "Q-2100-prior.md", ref="Q-2100", report="sol2")
    brief = make_brief(tmp_path, "Q-2100-quoted.md", ref="Q-2100", report="sol2")
    with pytest.raises(briefs.BriefError, match="reuses Jotarium Q-2100"):
        say.say("sol2", f'New brief: "{brief}"')
    assert v1_host.sent == []


def test_actual_dispatch_still_validates_report_owner(v1_host, tmp_path):
    v1_host.own_role = "sol1"
    brief = make_brief(tmp_path, "Q-2110.md", ref="Q-2110", report="astra")
    with pytest.raises(briefs.BriefError, match="Report owner mismatch"):
        say.say("cloud1", f"New brief: read {brief} and do exactly that.")
    assert v1_host.sent == []


def test_actual_dispatch_still_validates_unique_jotarium_item(v1_host, tmp_path):
    v1_host.own_role = "sol1"
    make_brief(tmp_path, "Q-2111-earlier.md", ref="Q-2111", report="sol1")
    brief = make_brief(tmp_path, "Q-2111-later.md", ref="Q-2111", report="sol1")
    with pytest.raises(briefs.BriefError, match="reuses Jotarium Q-2111"):
        say.say("cloud1", f"New brief: read {brief} and do exactly that.")
    assert v1_host.sent == []


def test_actual_dispatch_still_validates_missing_file(v1_host, tmp_path):
    v1_host.own_role = "sol1"
    missing = tmp_path / ".hx" / "briefs" / "Q-2112-absent.md"
    with pytest.raises(briefs.BriefError, match="brief file not found"):
        say.say("cloud1", f"New brief: read {missing} and do exactly that.")
    assert v1_host.sent == []


def test_actual_dispatch_still_validates_recipient_scope(v1_host, tmp_path):
    v1_host.own_role = "sol1"
    outside = tmp_path.parent / "outside-q2100-scope"
    brief = make_brief(tmp_path, "Q-2113-scope.md", ref="Q-2113", report="sol1",
                       blast=f"worktree {outside.as_posix()}")
    with pytest.raises(briefs.BriefError, match="outside receiver cloud1 write scope"):
        say.say("cloud1", f"New brief: read {brief} and do exactly that.")
    assert v1_host.sent == []


def test_actual_dispatch_retry_still_validates_report_owner(v1_host, tmp_path):
    v1_host.own_role = "sol1"
    brief = make_brief(tmp_path, "Q-2114.md", ref="Q-2114", report="sol1")
    body = f"New brief: read {brief} and do exactly that."
    sender = v1_host.members["dev-sol1"]
    target = v1_host.members["dev-cloud1"]
    path = say._write_outbox(say._sender_key(sender), sender["name"], target["name"],
                             body, body, session_id=target["session_id"])
    say._write_state(path, "queued-busy")
    brief.write_text(brief.read_text(encoding="utf-8").replace(
        "Report: hx say sol1", "Report: hx say astra"), encoding="utf-8")
    outcome, note, _ = say._deliver(v1_host, sender, "cloud1", body, path, retry=True,
                                    roster=v1_host.team("dev-"), ram={"free_gb": 4.0})
    assert outcome == "failed"
    assert "Report owner mismatch" in note
    assert v1_host.sent == []

def test_new_brief_bare_retry_still_validates_report_owner(v1_host, tmp_path):
    v1_host.own_role = "sol1"
    brief = make_brief(tmp_path, "Q-2115.md", ref="Q-2115", report="sol1")
    body = f"New brief: {brief}"
    sender = v1_host.members["dev-sol1"]
    target = v1_host.members["dev-cloud1"]
    path = say._write_outbox(say._sender_key(sender), sender["name"], target["name"],
                             body, body, session_id=target["session_id"])
    say._write_state(path, "queued-busy")
    brief.write_text(brief.read_text(encoding="utf-8").replace(
        "Report: hx say sol1", "Report: hx say astra"), encoding="utf-8")
    outcome, note, _ = say._deliver(v1_host, sender, "cloud1", body, path, retry=True,
                                    roster=v1_host.team("dev-"), ram={"free_gb": 4.0})
    assert outcome == "failed"
    assert "Report owner mismatch" in note
    assert v1_host.sent == []


@pytest.mark.parametrize("template", [
    "Follow {} and do exactly that.",
    "{}",
    "The OpenCode brief is at {}; follow it now.",
])
def test_ambiguous_or_imperative_brief_paths_require_validation(v1_host, tmp_path, template):
    v1_host.own_role = "lead"
    make_brief(tmp_path, "prior.md", ref="Q-2100", report="sol2")
    brief = make_brief(tmp_path, "actual.md", ref="Q-2100", report="sol2")
    with pytest.raises(briefs.BriefError, match="reuses Jotarium Q-2100"):
        say.say("sol2", template.format(brief))
    assert v1_host.sent == []


def test_direct_imperative_retry_still_requires_report_owner(v1_host, tmp_path):
    v1_host.own_role = "sol1"
    brief = make_brief(tmp_path, "actual.md", ref="Q-2122", report="sol2")
    sender = v1_host.members["dev-sol1"]
    target = v1_host.members["dev-cloud1"]
    body = f"Follow {brief} and do exactly that."
    path = say._write_outbox(say._sender_key(sender), sender["name"], target["name"],
                             body, body, session_id=target["session_id"])
    say._write_state(path, "queued-busy")
    outcome, note, _ = say._deliver(v1_host, sender, "cloud1", body, path, retry=True,
                                    roster=v1_host.team("dev-"), ram={"free_gb": 4.0})
    assert outcome == "failed"
    assert "Report owner mismatch" in note
    assert v1_host.sent == []
